"""Dựng chỉ mục RAG từ rag_docs/: cắt đoạn theo mục -> embedding (bge-m3 qua Ollama) -> rag_index/.

    python rag/build_index.py

Đầu ra:
  rag_index/chunks.jsonl   mỗi dòng một đoạn: id, destination, in_kb, source, title, section, url, text
  rag_index/vectors.npy    ma trận float32 [n_chunks, dim], đã chuẩn hóa (cosine = tích vô hướng)
  rag_index/meta.json      model embedding, số chiều, số đoạn, ngày dựng
Không có Ollama / bge-m3 thì vẫn ghi chunks.jsonl -> agent chỉ dùng BM25.
"""

import json
import os
import re
import sys
import time
import urllib.request
from datetime import date

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import config  # noqa: E402
import knowledge as kb  # noqa: E402

DOCS = os.path.join(ROOT, "rag_docs")
OUT = os.path.join(ROOT, "rag_index")
EMBED_MODEL = os.environ.get("RAG_EMBED_MODEL", "bge-m3")
MAX_CHARS = 900

# Mục không phục vụ du lịch (dân số, hành chính...) hoặc chỉ là danh sách tham khảo -> bỏ.
SKIP = re.compile(r"chú thích|tham khảo|liên kết|xem thêm|đọc thêm|ghi chú|hình ảnh|hành chính|dân số|dân cư|"
                  r"kinh tế|giáo dục|y tế|thể thao|kết nghĩa|danh nhân|vinh danh|chính trị|xã hội|"
                  r"thay đổi trong lịch sử|đơn vị|references|external links|see also|^connect$|^work$|"
                  r"^làm việc$|^liên lạc$", re.I)
NAMES = {d["id"]: d["name"] for d in kb.DESTINATIONS}


def parse(path):
    raw = open(path, encoding="utf-8").read()
    _, head, body = raw.split("---", 2)
    meta = dict(line.split(": ", 1) for line in head.strip().splitlines())
    return meta, body.strip()


def sections(body):
    """Tách theo tiêu đề == H2 ==, === H3 ===, ... -> [(đường dẫn mục, nội dung)]."""
    path, buf, out = [], [], []
    for line in body.splitlines():
        m = re.match(r"^(=+)\s*(.*?)\s*=+\s*$", line)
        if m:
            if buf:
                out.append((list(path), "\n".join(buf).strip()))
                buf = []
            level = len(m.group(1)) - 1
            path = path[:max(0, level - 1)] + [m.group(2)]
        else:
            buf.append(line)
    if buf:
        out.append((list(path), "\n".join(buf).strip()))
    return [(p, t) for p, t in out if t]


def split_text(text, limit=MAX_CHARS):
    """Gom đoạn văn tới ~limit ký tự; đoạn quá dài thì cắt theo câu."""
    parts, cur = [], ""
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    for p in paras:
        pieces = [p] if len(p) <= limit else re.split(r"(?<=[.!?])\s+", p)
        for s in pieces:
            if len(cur) + len(s) + 1 > limit and cur:
                parts.append(cur)
                cur = ""
            cur = (cur + "\n" + s).strip()
    if cur:
        parts.append(cur)
    return [p for p in parts if len(p) >= 80]          # bỏ mẩu quá ngắn (chỉ là nhãn)


def embed(texts):
    body = json.dumps({"model": EMBED_MODEL, "input": texts}).encode("utf-8")
    req = urllib.request.Request(config.OLLAMA_URL + "/api/embed", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())["embeddings"]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    manifest = json.load(open(os.path.join(DOCS, "manifest.json"), encoding="utf-8"))["docs"]
    chunks = []
    for d in manifest:
        meta, body = parse(os.path.join(DOCS, d["file"]))
        intro_done = False
        for path, text in sections(body):
            if any(SKIP.search(p.strip()) for p in path):
                continue
            label = " > ".join(path) if path else ("Giới thiệu" if not intro_done else "")
            intro_done = True
            for piece in split_text(text):
                chunks.append({"id": len(chunks), "destination": d["destination"], "in_kb": d["in_kb"],
                               "dest_name": NAMES.get(d["destination"], d["destination"]),
                               "source": d["source"], "title": d["title"], "section": label,
                               "url": d["url"], "lang": d["source"][:2], "text": piece})
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "chunks.jsonl"), "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    print("đoạn:", len(chunks), "| theo nguồn:",
          {s: sum(1 for c in chunks if c["source"] == s) for s in sorted({c["source"] for c in chunks})})

    t0, vecs = time.time(), []
    try:
        for i in range(0, len(chunks), 32):
            batch = ["%s — %s: %s" % (c["dest_name"], c["section"], c["text"]) for c in chunks[i:i + 32]]
            vecs += embed(batch)
            print("  embed %d/%d (%.0fs)" % (min(i + 32, len(chunks)), len(chunks), time.time() - t0), flush=True)
    except Exception as err:
        print("Không embed được (%s) -> chỉ có BM25." % err)
        vecs = []
    meta = {"built": date.today().isoformat(), "chunks": len(chunks), "embed_model": None, "dim": 0}
    if vecs:
        m = np.asarray(vecs, dtype=np.float32)
        m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
        np.save(os.path.join(OUT, "vectors.npy"), m)
        meta.update(embed_model=EMBED_MODEL, dim=int(m.shape[1]))
    json.dump(meta, open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8"), indent=1)
    print("xong:", meta, "%.0fs" % (time.time() - t0))


if __name__ == "__main__":
    main()
