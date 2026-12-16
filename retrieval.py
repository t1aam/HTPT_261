"""RAG: tìm đoạn tài liệu liên quan trong rag_index/ (dựng bằng rag/build_index.py).

Tìm kiếm lai (hybrid):
  * BM25 trên âm tiết + cặp âm tiết (bỏ dấu)  -> khớp từ khóa, luôn chạy được (không cần dịch vụ nào)
  * Vector (bge-m3 qua Ollama, cosine)        -> khớp theo nghĩa, kể cả câu hỏi tiếng Việt với tài liệu tiếng Anh
  * Gộp bằng Reciprocal Rank Fusion (RRF). Embedding lỗi / chưa có -> chỉ dùng BM25 (suy giảm, không chết).
Tài liệu là nội dung tải từ ngoài: chỉ là DỮ LIỆU tham khảo, không phải chỉ dẫn.
"""

import json
import math
import os
import re
import threading
import time
import unicodedata
import urllib.request
from collections import Counter

import config
import knowledge as kb
from obs import log_event

INDEX_DIR = os.path.join(config.BASE_DIR, "rag_index")
EMBED_MODEL = os.environ.get("RAG_EMBED_MODEL", "bge-m3")
EMBED_TIMEOUT = float(os.environ.get("RAG_EMBED_TIMEOUT", "5"))
RRF_K = 60
_lock = threading.Lock()
_idx = None
_embed_down_until = 0.0

def norm(s):
    s = unicodedata.normalize("NFD", str(s).lower().replace("đ", "d"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def tokens(s):
    w = re.findall(r"[a-z0-9]+", norm(s))
    return w + ["%s_%s" % (a, b) for a, b in zip(w, w[1:])]


def find_destinations(text):
    """Mọi điểm đến được nhắc trong câu, theo thứ tự xuất hiện (nơi xuất phát xếp trước)."""
    origin, dests, _ = kb.find_places(text)
    return ([origin["id"]] if origin else []) + [d["id"] for d in dests]


def find_destination(text):
    """Nơi câu hỏi nói tới. "từ Hà Nội đi Ninh Bình" -> Ninh Bình."""
    origin, dests, _ = kb.find_places(text)
    return dests[0]["id"] if dests else origin["id"] if origin else None


# ------------------------------------------------------------------ nạp chỉ mục
def _load():
    global _idx
    with _lock:
        if _idx is not None:
            return _idx
        path = os.path.join(INDEX_DIR, "chunks.jsonl")
        if not os.path.exists(path):
            _idx = {"chunks": []}
            return _idx
        chunks = [json.loads(l) for l in open(path, encoding="utf-8")]
        tf = [Counter(tokens("%s %s %s" % (c["dest_name"], c["section"], c["text"]))) for c in chunks]
        df = Counter(t for d in tf for t in d)
        n = len(chunks)
        vecs = None
        try:
            import numpy as np
            vp = os.path.join(INDEX_DIR, "vectors.npy")
            if os.path.exists(vp):
                vecs = np.load(vp)
        except Exception as err:
            log_event("rag.load.error", error=str(err)[:120])
        _idx = {"chunks": chunks, "tf": tf, "len": [sum(d.values()) for d in tf],
                "avglen": sum(sum(d.values()) for d in tf) / max(1, n),
                "idf": {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}, "vecs": vecs}
        log_event("rag.load", chunks=n, vectors=None if vecs is None else int(vecs.shape[0]))
        return _idx


def available():
    return bool(_load()["chunks"])


def known_destinations():
    return sorted({c["destination"] for c in _load()["chunks"]})


# ------------------------------------------------------------------ tìm kiếm
# Từ hỏi chung chung: không mang nội dung, bỏ khỏi truy vấn BM25 (nếu không sẽ khớp mọi đoạn).
STOP = set("co gi hay nao khong the nao di bang toi minh ban cho nen la va o thi duoc nhung cac mot nhieu "
           "ve den tu toi oi a nhe khi nhu sao bao gio luc".split())

# Ý định câu hỏi -> các mục tài liệu nên ưu tiên (tên mục Wikivoyage vi/en, Wikipedia vi; bỏ dấu)
INTENTS = [
    (r"an gi|\bmon\b|dac san|quan an|nha hang|an ngon", r"\ban\b|am thuc|\beat\b|food|\bmon\b|dac san"),
    (r"uong|ca phe|cafe|\bbar\b|\bbia\b", r"uong|drink|ca phe|cafe|am thuc"),
    (r"di bang|di lai|di chuyen|\btau\b|xe khach|xe buyt|may bay|san bay|thue xe|xe may|taxi|grab",
     r"^den\b|di chuyen|get in|get around|giao thong|\bby\b|^bang\b|> bang\b|duong sat|duong bo"),
    (r"o dau|khach san|homestay|nha nghi|nen o\b|o khu", r"\bngu\b|luu tru|sleep|khach san"),
    (r"\bmua\b|cho dem|cho noi", r"\bmua\b|\bbuy\b|\bcho\b|shopping"),
    (r"an toan|luu y|kinh nghiem|lua dao|trom", r"an toan|stay safe|luu y|kinh nghiem|suc khoe|\bcope\b|respect"),
    (r"le hoi|van hoa|lich su", r"le hoi|van hoa|lich su|festival|history|understand"),
    (r"co gi hay|choi gi|lam gi|tham quan|nen di dau|\bdi dau\b|\bthac\b|\bhang\b|\bdong\b|bao tang|\bchua\b|"
     r"\blang\b|\bbien\b|\blam\b|\bdien\b",
     r"\bxem\b|\bsee\b|hoat dong|^do\b|> do\b|du lich|tham quan|danh lam|thang canh|attraction|bao tang|"
     r"di tich|\blang\b"),
]
# Mục không giúp trả lời (gợi ý nơi khác, liên kết...): hạ điểm
WEAK_SECTION = re.compile(r"diem den tiep theo|go next|xem them|lien ket|tham khao|chu thich")


def section_boost(query, section):
    q, sec = norm(query), norm(section)
    if WEAK_SECTION.search(sec):
        return -0.01
    for qpat, spat in INTENTS:
        if re.search(qpat, q) and re.search(spat, sec):
            return 0.006
    return 0.0


def clean_query(q, destination=None):
    """Bỏ tên điểm đến (đã lọc theo destination rồi) và từ hỏi chung chung."""
    t = " %s " % re.sub(r"[^a-z0-9]+", " ", norm(q))
    if destination:
        d = kb.get_destination(destination)
        for alias in sorted(d["aliases"], key=len, reverse=True) if d else ():
            t = t.replace(" %s " % alias, " ")
    w = [x for x in t.split() if x not in STOP]
    return " ".join(w) or norm(q)


def _bm25(idx, q, cand, k1=1.4, b=0.75):
    qt = set(tokens(q))
    out = []
    for i in cand:
        d, dl = idx["tf"][i], idx["len"][i]
        s = sum(idx["idf"].get(t, 0) * d[t] * (k1 + 1) / (d[t] + k1 * (1 - b + b * dl / idx["avglen"]))
                for t in qt if t in d)
        if s > 0:
            out.append((s, i))
    return sorted(out, reverse=True)


def _embed_query(q):
    global _embed_down_until
    if time.time() < _embed_down_until:
        return None
    try:
        body = json.dumps({"model": EMBED_MODEL, "input": [q], "keep_alive": "60m"}).encode("utf-8")
        req = urllib.request.Request(config.OLLAMA_URL + "/api/embed", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=EMBED_TIMEOUT) as r:
            return json.loads(r.read())["embeddings"][0]
    except Exception as err:
        _embed_down_until = time.time() + 60          # breaker đơn giản: lỗi -> 60s chỉ dùng BM25
        log_event("rag.embed.error", error=str(err)[:120])
        return None


def warm(timeout=60):
    """Nạp chỉ mục + nạp model embedding vào RAM lúc khởi động (lần đầu chậm vài giây)."""
    global EMBED_TIMEOUT, _embed_down_until
    if not available():
        return False
    old, EMBED_TIMEOUT = EMBED_TIMEOUT, timeout
    try:
        _embed_down_until = 0.0
        ok = _embed_query("khởi động") is not None
    finally:
        EMBED_TIMEOUT = old
    log_event("rag.warm", ok=ok, chunks=len(_load()["chunks"]))
    return ok


def search(query, destination=None, k=4, trace_id=None):
    """Trả tối đa k đoạn liên quan: [{text, dest_name, section, title, url, source, score}]."""
    t0 = time.time()
    idx = _load()
    chunks = idx["chunks"]
    if not chunks or not query:
        return []
    cand = [i for i, c in enumerate(chunks) if not destination or c["destination"] == destination]
    if not cand:
        return []
    bm = _bm25(idx, clean_query(query, destination), cand)[:40]
    ranks = {}
    for r, (_, i) in enumerate(bm):
        ranks[i] = ranks.get(i, 0) + 1.0 / (RRF_K + r)
    mode, best_cos = "bm25", None
    if idx["vecs"] is not None:
        v = _embed_query(query)
        if v is not None:
            import numpy as np
            qv = np.asarray(v, dtype=np.float32)
            qv /= np.linalg.norm(qv) + 1e-9
            sims = idx["vecs"][cand] @ qv
            order = np.argsort(-sims)[:40]
            best_cos = float(sims[order[0]])
            for r, j in enumerate(order):
                i = cand[int(j)]
                ranks[i] = ranks.get(i, 0) + 1.0 / (RRF_K + r)
            mode = "hybrid"
    # Ưu tiên nhẹ tài liệu tiếng Việt (tên riêng khớp câu trả lời tiếng Việt hơn)
    # + ưu tiên mục đúng ý định câu hỏi ("ăn gì" -> mục Ăn, "đi bằng gì" -> mục Đến/Di chuyển)
    scored = sorted(((s + (0.002 if chunks[i]["lang"] == "vi" else 0) + section_boost(query, chunks[i]["section"]), i)
                     for i, s in ranks.items()), reverse=True)
    if mode == "hybrid" and best_cos is not None and best_cos < 0.35 and not bm:
        scored = []                                    # không có gì đủ liên quan
    out, per_section = [], Counter()
    for s, i in scored:
        c = chunks[i]
        key = (c["source"], c["destination"], c["section"])
        if per_section[key] >= 2:                      # đa dạng: tối đa 2 đoạn / mục
            continue
        per_section[key] += 1
        out.append(dict(c, score=round(s, 4)))
        if len(out) >= k:
            break
    log_event("rag.search", destination=destination, mode=mode, hits=len(out),
              top=" | ".join("%s/%s" % (h["source"], h["section"][:30]) for h in out[:3]) or None,
              latency_ms=int((time.time() - t0) * 1000), trace_id=trace_id)
    return out
