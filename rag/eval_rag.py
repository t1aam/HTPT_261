"""Đánh giá trước/sau RAG: cùng câu hỏi, tắt RAG (retrieval.available=False) và bật RAG.
Chấm: trả lời có chứa từ khóa đúng (thực tế đã biết), có trích nguồn, latency."""
import sys, os, json, time, uuid
sys.path.insert(0, sys.argv[1])
os.chdir(sys.argv[1])
sys.stdout.reconfigure(encoding="utf-8")
import planner, retrieval, knowledge as kb

Q = [
    ("Ninh Bình có gì hay để chơi", ["trang an", "tam coc", "bai dinh", "hang mua", "hoa lu"]),
    ("Đi Ninh Bình từ Hà Nội bằng gì", ["xe", "tau", "km", "gio"]),
    ("Hà Giang có gì hay, nên đi đâu", ["dong van", "ma pi leng", "lung cu", "meo vac", "quan ba"]),
    ("Kinh nghiệm đi Hà Giang bằng xe máy", ["xe may", "deo", "ma pi leng", "dong van"]),
    ("Quy Nhơn có gì hay", ["ky co", "eo gio", "ghenh rang", "thap", "bien"]),
    ("Quy Nhơn ăn gì ngon", ["banh xeo", "bun cha ca", "hai san", "nem", "banh it"]),
    ("Phong Nha có gì hay", ["hang", "dong", "son doong", "thien duong", "ke bang"]),
    ("Đi Phong Nha bằng tàu hỏa thế nào", ["dong hoi", "tau", "ga"]),
    ("Cần Thơ có gì hay", ["cai rang", "cho noi", "ninh kieu", "mien tay"]),
    ("Cần Thơ ăn gì ngon", ["banh", "lau", "hu tieu", "ca"]),
    ("Mũi Né có gì hay", ["doi cat", "suoi tien", "lang chai", "phan thiet", "luot van"]),
    ("Đi Mũi Né từ Sài Gòn bằng gì", ["xe", "tau", "phan thiet"]),
    ("Đi Sa Pa bằng tàu thế nào", ["lao cai", "tau", "ga"]),
    ("Sa Pa có lễ hội gì", ["le hoi", "hmong", "dao", "cho"]),
    ("Hà Nội có bảo tàng nào nên đi", ["bao tang", "lich su", "dan toc", "phu nu", "my thuat"]),
    ("Huế có lăng tẩm nào nên đi", ["tu duc", "khai dinh", "minh mang", "gia long"]),
    ("Hội An đi lại bằng gì trong phố cổ", ["xe dap", "di bo", "pho co"]),
    ("Đà Lạt có thác nào đẹp", ["thac", "datanla", "prenn", "pongour", "voi"]),
    ("Phú Quốc có chợ đêm không", ["cho dem", "duong dong", "hai san"]),
    ("Kinh nghiệm an toàn khi đi Nha Trang", ["luu y", "an toan", "bien", "trom", "gia"]),
    # điểm thêm 15/12 (34 tỉnh thành)
    ("Đồng Tháp có món gì ngon", ["hu tieu", "nem", "ca loc", "ca linh", "bong dien dien"]),
    ("Đi Côn Đảo bằng gì", ["may bay", "tau", "soc trang", "vung tau"]),
    ("Cao Bằng có thác nào đẹp", ["ban gioc", "nguom ngao", "trung khanh"]),
    ("Mộc Châu có đặc sản gì", ["be chao", "sua", "che", "man", "thit trau"]),
    ("Lý Sơn mua gì làm quà", ["toi", "hanh", "rong bien"]),
    ("Buôn Ma Thuột có bảo tàng nào", ["bao tang", "ca phe", "dan toc", "dak lak"]),
    ("Châu Đốc có lễ hội gì", ["ba chua xu", "nui sam", "via ba", "le hoi"]),
    ("Điện Biên có di tích lịch sử nào", ["a1", "muong phang", "chien thang", "him lam", "de cat"]),
]


def run(text, rag):
    orig = retrieval.available
    if not rag:
        retrieval.available = lambda: False
    try:
        ctx = planner.Ctx(trace_id=str(uuid.uuid4()))
        t0 = time.time()
        r = planner.handle_request({"text": text}, ctx)
        dt = time.time() - t0
    finally:
        retrieval.available = orig
    out = r.get("output") or {}
    ans = r.get("answer") or json.dumps(out, ensure_ascii=False)
    return r.get("capability"), r.get("status"), ans, dt


MODES = (False, True) if len(sys.argv) < 4 else (sys.argv[3] == "rag",)
rows = []
for text, kws in Q:
    for rag in MODES:
        cap, st, ans, dt = run(text, rag)
        n = kb.norm(ans)
        hit = sum(1 for k in kws if k in n)
        rows.append(dict(q=text, rag=rag, cap=cap, status=st, hit=hit, n_kw=len(kws),
                         cite=("nguon tai lieu" in n or "nguon du lieu cua nhom" in n), dt=round(dt, 1), ans=ans))
        print(f"{'RAG ' if rag else 'BASE'} {cap:22} {st:8} kw={hit}/{len(kws)} {dt:5.1f}s | {text}", flush=True)

json.dump(rows, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for rag in MODES:
    R = [r for r in rows if r["rag"] == rag]
    any_hit = sum(1 for r in R if r["hit"] >= 1)
    good = sum(1 for r in R if r["hit"] >= 2)
    print(f"\n{'RAG ' if rag else 'BASE'}: >=1 kw {any_hit}/{len(R)}, >=2 kw {good}/{len(R)}, "
          f"cite {sum(r['cite'] for r in R)}/{len(R)}, median {sorted(r['dt'] for r in R)[len(R)//2]}s, "
          f"caps {sorted(set(r['cap'] for r in R))}")
