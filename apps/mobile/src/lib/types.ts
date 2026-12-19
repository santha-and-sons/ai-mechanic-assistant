// Shapes returned by the API (rag/src/mechanic_rag/app/handler.py).

export type Vehicle = {
  vehicle_id: string;
  label: string;
  make?: string;
  model?: string;
  years?: string[];
  engine?: string | null;
  chunks_indexed?: number;
  chunks_total?: number;
  status?: 'indexed' | 'available' | 'queued' | 'indexing' | 'ready' | 'failed';
  stage?: string;
  error?: string;
};

export type Hit = {
  n: number;
  chunk_id: string;
  page_key: string;
  kind: string;
  title: string;
  section: string;
  text: string;
  image_ids: string[];
  path: string;
  from_other_variant: boolean;
};

export type Answer = {
  question: string;
  answer: string;
  hits: Hit[];
  cited: number[];
  model: string;
  searches: { query: string; new: number }[];
  followups: string[];
  ask: { question: string; options: string[] } | null;
};

export type Page = { n: number; title: string; section: string; kind: string };

export type ChatEvent =
  | { type: 'search'; i: number; query: string }
  | { type: 'found'; i: number; new: number; pages: Page[] }
  | { type: 'skip'; query: string; reason: 'repeat' | 'limit' }
  | { type: 'text'; delta: string }
  | { type: 'thought' }
  | { type: 'ask'; question: string; options: string[] }
  | { type: 'done'; answer: Answer }
  | { type: 'error'; status: number; error: string };

export type Step =
  | { kind: 'search'; i: number; query: string; state: 'run' | 'done'; new?: number; pages?: Page[] }
  | { kind: 'thought'; text: string }
  | { kind: 'skip'; query: string; reason: string };

export type Message =
  | { role: 'user'; text: string; photo?: string }  // photo: the picture sent with it (a file on the phone)
  | { role: 'note'; text: string }
  | {
      role: 'bot';
      live: boolean;
      steps: Step[];
      text: string;
      hits?: Hit[];
      cited?: number[];
      model?: string;
      searches?: Answer['searches'];
      followups?: string[];
      ask?: Answer['ask'];
      secs?: number;
      error?: string;
      stopped?: boolean;  // Stop was pressed while it was answering
      // thumbs up / down (components/Vote.tsx); fid names the vote on the server
      fid?: string;
      vote?: 'up' | 'down';
      comment?: string;
      why?: boolean;
      voteErr?: string;
    };

export type UploadPart = { n: number; filename: string; size: number; pages?: number };

export type Upload = {
  id: string;
  title: string;
  filename: string;
  size: number;
  parts: UploadPart[];
  vehicle_id: string;
  vehicle_label: string;
  status: 'waiting' | 'queued' | 'processing' | 'ready' | 'failed' | 'deleting' | 'deleted';
  stage?: string;
  error?: string;
  pages?: number;
  chunks?: number;
  ocr_pages?: number;
  created: string;
  detected?: { matched?: string; confidence?: string; evidence?: string };
};

export type Job = {
  vehicle_id: string;
  label: string;
  status: string;
  stage?: string;
  error?: string;
  updated: string;
  reused?: number;
  embedded?: number;
};

export type Post = { url: string; fields: Record<string, string> };
