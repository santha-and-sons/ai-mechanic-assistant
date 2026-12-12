"""Embedding request bodies and pacing, with a fake Bedrock client (no AWS calls)."""

from __future__ import annotations

import io
import json
import unittest

from mechanic_rag import embed


class FakeClient:
    def __init__(self):
        self.bodies = []

    def invoke_model(self, modelId, body, **_):
        b = json.loads(body)
        self.bodies.append(b)
        n = len(b["texts"])
        return {"body": io.BytesIO(json.dumps({"embeddings": {"float": [[3.0, 4.0]] * n}}).encode())}


@unittest.skipUnless(embed.COHERE, "default model is Cohere")
class CohereEmbedTest(unittest.TestCase):
    def test_documents_and_queries_are_marked(self):
        c = FakeClient()
        embed.embed_texts(c, ["a", "b"])
        embed.embed_texts(c, ["q"], query=True)
        self.assertEqual(c.bodies[0]["input_type"], "search_document")
        self.assertEqual(c.bodies[1]["input_type"], "search_query")

    def test_vectors_normalised_and_long_text_cut(self):
        c = FakeClient()
        vecs = embed.embed_texts(c, ["x" * 5000])
        self.assertAlmostEqual(vecs[0][0], 0.6)
        self.assertEqual(len(c.bodies[0]["texts"][0]), embed.MAX_INPUT_CHARS)

    def test_dimensions(self):
        self.assertEqual(embed.DIMENSIONS, 1024)


if __name__ == "__main__":
    unittest.main()
