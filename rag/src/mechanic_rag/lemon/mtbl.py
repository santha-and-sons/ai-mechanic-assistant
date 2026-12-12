"""Read-only MTBL (sorted string table) reader.

MTBL is the key-value file format LEMON ships its manuals in (`pages.mtbl`,
`images.mtbl`). This is a Python port of the parts of `oxidized-mtbl` (in LEMON's
source tarball) needed to look keys up and iterate:

    [data block]...[data block][index block][512-byte metadata trailer]

- Trailer: little-endian u64 fields (index offset, block size, compression, counts),
  magic 0x4D54424C in the last 4 bytes.
- Block on disk: varint64 length, u32 CRC32C, then the (compressed) block bytes.
  Data blocks use the file's compression; the index block is stored uncompressed.
- Block contents: LevelDB-style prefix-compressed entries
  (varint shared, varint non_shared, varint value_len, key suffix, value),
  followed by u32 restart offsets and a u32 restart count.
- Index block: one entry per data block; key >= the block's last key and
  < the next block's first key; value = varint64 file offset of the block.

The source only needs `size` and `read(offset, length)`, so the same reader works on
a local file or on an S3 object through HTTP range requests (one request per block).
"""

from __future__ import annotations

import bisect
import hashlib
import os
import pickle
import struct
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol

METADATA_SIZE = 512
MAGIC_V2 = 0x4D54424C
MAGIC_V1 = 0x77846676

COMPRESSION_NONE, COMPRESSION_SNAPPY, COMPRESSION_ZLIB, COMPRESSION_ZSTD = 0, 1, 2, 5


class ByteSource(Protocol):
    size: int

    def read(self, offset: int, length: int) -> bytes: ...

    @property
    def cache_id(self) -> str: ...


class LocalFile:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.size = self.path.stat().st_size
        self._fd: int | None = os.open(self.path, os.O_RDONLY)

    def read(self, offset: int, length: int) -> bytes:
        return os.pread(self._fd, length, offset)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __del__(self) -> None:
        self.close()

    @property
    def cache_id(self) -> str:
        return f"file:{self.path.resolve()}:{self.size}"


class S3Object:
    """Ranged reads from one S3 object (no full download)."""

    def __init__(self, bucket: str, key: str, client=None):
        if client is None:
            import boto3
            from botocore.config import Config

            # Pages are read by many threads at once (ingest's workers): enough connections for
            # them all, or each read beyond 10 opens a new one ("Connection pool is full").
            client = boto3.client("s3", config=Config(max_pool_connections=64))
        self.bucket, self.key, self._s3 = bucket, key, client
        head = client.head_object(Bucket=bucket, Key=key)
        self.size = head["ContentLength"]
        self._etag = head["ETag"].strip('"')
        self.bytes_fetched = 0
        self.requests = 0

    def read(self, offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        end = offset + length - 1
        from botocore.exceptions import BotoCoreError

        for attempt in range(6):  # botocore doesn't retry a body that drops or stalls mid-read
            try:
                body = self._s3.get_object(Bucket=self.bucket, Key=self.key, Range=f"bytes={offset}-{end}")["Body"].read()
                break
            except BotoCoreError:  # network errors only; S3 errors (ClientError) still raise
                if attempt == 5:
                    raise
                time.sleep(min(30, 1.0 * 2 ** attempt))
        self.bytes_fetched += len(body)
        self.requests += 1
        return body

    @property
    def cache_id(self) -> str:
        return f"s3://{self.bucket}/{self.key}@{self._etag}"


@dataclass(frozen=True)
class Metadata:
    file_version: int
    index_block_offset: int
    data_block_size: int
    compression: int
    count_entries: int
    count_data_blocks: int
    bytes_data_blocks: int
    bytes_index_block: int
    bytes_keys: int
    bytes_values: int

    @classmethod
    def parse(cls, trailer: bytes) -> "Metadata":
        if len(trailer) != METADATA_SIZE:
            raise ValueError("MTBL trailer must be 512 bytes")
        magic = struct.unpack_from("<I", trailer, METADATA_SIZE - 4)[0]
        if magic == MAGIC_V2:
            version = 2
        elif magic == MAGIC_V1:
            version = 1
        else:
            raise ValueError(f"not an MTBL file (magic {magic:#x})")
        return cls(version, *struct.unpack_from("<9Q", trailer, 0))


def read_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    """Decode an unsigned LEB128 varint; returns (value, new_pos)."""
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7


def iter_block(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """Yield (key, value) for every entry in a decompressed block, in order."""
    if len(data) < 8:
        raise ValueError("block too short")
    num_restarts = struct.unpack_from("<I", data, len(data) - 4)[0]
    limit = len(data) - (1 + num_restarts) * 4
    if limit < 0:
        raise ValueError("block restart array larger than block (u64 restarts not supported)")
    mv = memoryview(data)
    pos, key = 0, b""
    while pos < limit:
        shared, non_shared, value_len = data[pos], data[pos + 1], data[pos + 2]
        if (shared | non_shared | value_len) < 128:
            pos += 3
        else:
            shared, pos = read_varint(mv, pos)
            non_shared, pos = read_varint(mv, pos)
            value_len, pos = read_varint(mv, pos)
        key = key[:shared] + bytes(mv[pos : pos + non_shared])
        pos += non_shared
        yield key, bytes(mv[pos : pos + value_len])
        pos += value_len


def _decompressor(kind: int):
    if kind == COMPRESSION_NONE:
        return lambda b: b
    if kind == COMPRESSION_ZLIB:
        import zlib

        return zlib.decompress
    if kind == COMPRESSION_ZSTD:
        try:
            from compression import zstd  # Python 3.14+

            return zstd.decompress
        except ImportError:
            import zstandard

            local = threading.local()  # ZstdDecompressor objects are not thread-safe

            def decompress(b: bytes) -> bytes:
                d = getattr(local, "d", None)
                if d is None:
                    d = local.d = zstandard.ZstdDecompressor()
                return d.decompressobj().decompress(b)

            return decompress
    if kind == COMPRESSION_SNAPPY:
        import snappy  # optional; not used by LEMON

        return snappy.decompress
    raise ValueError(f"unsupported MTBL compression {kind}")


def _cache_dir() -> Path:
    return Path(os.environ.get("MECHANIC_RAG_CACHE", Path.home() / ".cache" / "mechanic-rag"))


def _s3_download(url: str, dest: Path) -> bool:
    """Best-effort download of a cache file; False if it is missing or unreadable."""
    try:
        import boto3

        bucket, _, key = url.removeprefix("s3://").partition("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        boto3.client("s3").download_file(bucket, key, str(tmp))
        tmp.replace(dest)
        return True
    except Exception:
        return False


def index_cache_name(source: "ByteSource") -> str:
    """File name the parsed index of `source` is cached under (locally and in S3)."""
    return hashlib.sha256(source.cache_id.encode()).hexdigest()[:24] + ".pickle"


class MtblReader:
    """Point lookups and ordered iteration over an MTBL file.

    The index block (60 MB for LEMON's pages.mtbl) is read once and its parsed form
    cached on disk, so later runs start without refetching it.
    """

    def __init__(self, source: ByteSource, *, block_cache_size: int = 256, use_disk_cache: bool = True):
        self.source = source
        self.meta = Metadata.parse(source.read(source.size - METADATA_SIZE, METADATA_SIZE))
        if self.meta.file_version != 2:
            raise ValueError("only MTBL format v2 is supported")
        self._decompress = _decompressor(self.meta.compression)
        self._index_keys, self._index_offsets = self._load_index(use_disk_cache)
        self._blocks: OrderedDict[int, list[tuple[bytes, bytes]]] = OrderedDict()
        self._block_cache_size = block_cache_size
        self._lock = threading.Lock()

    # -- index ---------------------------------------------------------------
    def _load_index(self, use_disk_cache: bool) -> tuple[list[bytes], list[int]]:
        """Parsed index from: local cache -> shared S3 cache -> parse the file itself.

        The shared cache (env MECHANIC_MTBL_INDEX_S3=s3://bucket/prefix/) lets a fresh
        Lambda container skip parsing millions of index entries on cold start.
        """
        cache_file = None
        digest = hashlib.sha256(self.source.cache_id.encode()).hexdigest()[:24]
        s3_cache = os.environ.get("MECHANIC_MTBL_INDEX_S3", "")
        if use_disk_cache:
            cache_file = _cache_dir() / "mtbl-index" / f"{digest}.pickle"
            if cache_file.exists():
                with cache_file.open("rb") as fh:
                    return pickle.load(fh)
            if s3_cache and _s3_download(f"{s3_cache.rstrip('/')}/{digest}.pickle", cache_file):
                with cache_file.open("rb") as fh:
                    return pickle.load(fh)

        start = self.meta.index_block_offset
        raw = self.source.read(start, self.source.size - METADATA_SIZE - start)
        length, pos = read_varint(raw, 0)
        block = raw[pos + 4 : pos + 4 + length]  # skip CRC; index is uncompressed
        keys: list[bytes] = []
        offsets: list[int] = []
        for key, value in iter_block(block):
            keys.append(key)
            offsets.append(read_varint(value, 0)[0])

        if cache_file is not None:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(".tmp")
            with tmp.open("wb") as fh:
                pickle.dump((keys, offsets), fh, protocol=pickle.HIGHEST_PROTOCOL)
            tmp.replace(cache_file)
        return keys, offsets

    @property
    def block_count(self) -> int:
        return len(self._index_offsets)

    # -- blocks --------------------------------------------------------------
    def _block_end(self, i: int) -> int:
        if i + 1 < len(self._index_offsets):
            return self._index_offsets[i + 1]
        return self.meta.index_block_offset

    def block(self, i: int) -> list[tuple[bytes, bytes]]:
        """Decoded entries of data block i. Safe to call from several threads."""
        offset = self._index_offsets[i]
        with self._lock:
            cached = self._blocks.get(offset)
            if cached is not None:
                self._blocks.move_to_end(offset)
                return cached
        raw = self.source.read(offset, self._block_end(i) - offset)
        length, pos = read_varint(raw, 0)
        data = self._decompress(raw[pos + 4 : pos + 4 + length])
        entries = list(iter_block(data))
        with self._lock:
            self._blocks[offset] = entries
            while len(self._blocks) > self._block_cache_size:
                self._blocks.popitem(last=False)
        return entries

    # -- public API ----------------------------------------------------------
    def get(self, key: bytes | str) -> bytes | None:
        if isinstance(key, str):
            key = key.encode()
        i = bisect.bisect_left(self._index_keys, key)
        if i >= len(self._index_keys):
            return None
        entries = self.block(i)
        j = bisect.bisect_left(entries, key, key=lambda kv: kv[0])
        if j < len(entries) and entries[j][0] == key:
            return entries[j][1]
        return None

    def iter_from(self, start: bytes | str = b"") -> Iterator[tuple[bytes, bytes]]:
        if isinstance(start, str):
            start = start.encode()
        i = bisect.bisect_left(self._index_keys, start)
        for b in range(i, len(self._index_keys)):
            for key, value in self.block(b):
                if key >= start:
                    yield key, value

    def iter_prefix(self, prefix: bytes | str) -> Iterator[tuple[bytes, bytes]]:
        if isinstance(prefix, str):
            prefix = prefix.encode()
        for key, value in self.iter_from(prefix):
            if not key.startswith(prefix):
                return
            yield key, value
