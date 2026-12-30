# -*- coding: utf-8 -*-
"""Kiểm tra gemini_quota với server Gemini GIẢ trên máy (không tốn lượt thật, cần Ollama đang chạy).
python training/test_quota.py"""
import json, os, re, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()
os.environ.setdefault("GEMINI_QUOTA_DB", os.path.join(TMP, "q.sqlite")); os.environ.setdefault("STATE_DIR", TMP)
sys.path.insert(0, ROOT); os.chdir(ROOT); sys.stdout.reconfigure(encoding="utf-8")
import config, gemini_quota as quota
M = "gemini-3.1-flash-lite"
if sys.argv[1:] == ["take"]:                        # tiến trình con: tranh lượt với tiến trình khác
    n = 0
    for _ in range(20):
        try: quota.take(M); n += 1
        except quota.QuotaExceeded: pass
    print("TAKEN", n); sys.exit()
import llm, planner
MODE, CALLS = {"v": "ok"}, []
def body429(daily):
    qid = "GenerateRequestsPerDayPerProjectPerModel-FreeTier" if daily else "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    return {"error": {"code": 429, "details": [{"@type": "QuotaFailure", "violations": [{"quotaId": qid, "quotaValue": "500" if daily else "15"}]},
                                              {"@type": "RetryInfo", "retryDelay": "3s"}]}}
class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); nlu = "responseMimeType" in req["generationConfig"]
        CALLS.append("nlu" if nlu else "write"); code = 200
        if MODE["v"] != "ok": code, out = 429, body429(MODE["v"] == "day")
        else:
            p = req["contents"][0]["parts"][0]["text"]
            text = '{"intent":"travel_plan","destination":"hue","days":3,"people":2}' if nlu else re.split(r"\n\nHãy trả lời", p.split("DỮ LIỆU (số liệu đã đúng):\n")[-1])[0]
            out = {"candidates": [{"content": {"parts": [{"text": text}]}}], "usageMetadata": {"totalTokenCount": 3000}}
        raw = json.dumps(out).encode(); self.send_response(code); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def log_message(self, *a): pass
srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake); threading.Thread(target=srv.serve_forever, daemon=True).start()
config.GEMINI_URL = "http://127.0.0.1:%d" % srv.server_port; llm._gem["key"] = "gia"
planner.log_event = llm.log_event = quota.log_event = lambda *a, **k: None
def reset(rpd=450, rpm=12, mode="ok"):
    con = quota._db(); [con.execute("DELETE FROM " + t) for t in ("calls", "state", "cache")]; con.close()
    config.GEMINI_RPD, config.GEMINI_RPM, MODE["v"] = rpd, rpm, mode; CALLS.clear(); llm._gem.update(fails=0, open_until=0); llm._nlu.update(fails=0, open_until=0)
def ask(q):
    n, t = len(CALLS), time.time(); r = planner.handle_request({"text": q}, planner.Ctx(trace_id="t"))
    assert r["status"] in ("ok", "partial") and r["answer"], r["status"]
    who = lambda m: "Gemini" if llm.is_gemini(m) else "Qwen" if "travel-" in str(m) else str(m)
    return who(r["llm"]["nlu"]), who(r["llm"]["answer"]), len(CALLS) - n, round(time.time() - t, 1)
fails = []
def check(name, ok, note): print("ĐẠT " if ok else "HỎNG", name, "|", note); ok or fails.append(name)
Q = "Đi Huế 3 ngày 2 người, câu số %d"
reset(); a = ask(Q % 1); b = ask(Q % 1); check("1. câu lặp lại không tốn lượt", a[:3] == ("Gemini", "Gemini", 2) and b[:3] == ("Gemini", "Gemini", 0), "lần 1 %s, lần 2 %s, token đếm được %s" % (a, b, quota.info(M)["tokens_today"]))
reset(rpm=12); R = [ask(Q % i) for i in range(12)]; check("2. hỏi dồn 12 câu: không vượt 12 lượt/phút", len(CALLS) <= 12 and R[0][1] == "Gemini" and any(r[0] != "Gemini" and r[1] == "Gemini" for r in R), "%d lượt; (đọc, viết) = %s" % (len(CALLS), [r[:2] for r in R]))
reset(rpd=10, rpm=0); R = [ask(Q % i) for i in range(9)]; check("3. gần hết lượt ngày: đọc hiểu nhường trước, rồi tới viết", len(CALLS) == 10 and R[-1][0] != "Gemini" and R[-1][1] != "Gemini", "%d lượt; %s" % (len(CALLS), [r[:2] for r in R]))
reset(mode="minute"); a = ask(Q % 1); b = ask(Q % 2); MODE["v"] = "ok"; time.sleep(4.5); c = ask(Q % 3); check("4. 429 theo phút: chuyển ngay, 4 s sau tự quay lại", a[2] == 1 and b[2] <= 1 and c[:2] == ("Gemini", "Gemini"), "%s %s rồi %s" % (a, b, c))
reset(mode="day"); a = ask(Q % 1); MODE["v"] = "ok"; b = ask(Q % 2); i = quota.info(M); check("5. 429 hết ngày: nghỉ tới giờ reset, không gọi thêm", a[2] == 1 and b[2] == 0 and i["limit_day"] == 500, "%s %s; reset %s; giới hạn %s (%s)" % (a, b, i["reset_at"], i["limit_day"], i["limit_day_source"]))
reset(); P = [subprocess.Popen([sys.executable, __file__, "take"], stdout=subprocess.PIPE, text=True) for _ in range(3)]
n = [int(re.search(r"TAKEN (\d+)", p.communicate()[0]).group(1)) for p in P]; check("6. 3 tiến trình cùng lúc dùng chung quota", sum(n) == 12, "mỗi tiến trình lấy %s lượt, tổng %d/12" % (n, sum(n)))
config.GEMINI_QUOTA_DB = os.path.join(TMP, "khong", "co", "q.sqlite"); a = ask(Q % 99); check("7. file quota hỏng: agent vẫn trả lời", a[1] == "Gemini", str(a))
print("\nKẾT QUẢ:", "ĐẠT HẾT" if not fails else "HỎNG: " + ", ".join(fails)); sys.exit(bool(fails))
