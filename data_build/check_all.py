# -*- coding: utf-8 -*-
"""Quét mọi điểm đến x số ngày x số người x nơi đi x tháng: không lỗi, giá tăng theo mức, lịch đủ ngày, không trùng điểm.
Chạy: python data_build/check_all.py   (không cần mạng, không cần LLM)"""
import collections
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.stdout.reconfigure(encoding="utf-8")
import knowledge as kb
import pricing

t0, n, bad = time.time(), 0, collections.Counter()
ex = {}


def fail(kind, msg):
    bad[kind] += 1
    ex.setdefault(kind, []).append(msg)


for d in kb.DESTINATIONS:
    for days in range(1, 15):
        for people, origin, month in ((1, None, 12), (2, "ho_chi_minh", 7), (5, "da_nang", 4)):
            if origin == d["id"]:
                continue
            n += 1
            tag = "%s %dd %dp từ %s" % (d["id"], days, people, origin)
            b = kb.estimate_budget(d, days, people, None, None, month, origin)
            v = list(b["all_styles_vnd"].values())
            if any(x >= y for x, y in zip(v, v[1:])):
                fail("giá không tăng theo mức", "%s %s" % (tag, v))
            if not b["range_vnd"][0] <= b["total_vnd"] <= b["range_vnd"][1]:
                fail("tổng ngoài khoảng", tag)
            if sum(r["days"] for r in b["route"]) != days:
                fail("lộ trình sai số ngày", tag)
            if min(b["breakdown_vnd"].values()) < 0:
                fail("khoản âm", tag)
            route = [(kb.get_destination(r["id"]), r["days"]) for r in b["route"]]
            for rainy in (False, True):
                plan, _ = kb.build_trip(route, rainy, pricing.TICKET_CAP[b["style"]])
                if [x["day"] for x in plan] != list(range(1, days + 1)):
                    fail("lịch sai số ngày", tag)
                acts = [a for x in plan for a in x["activities"]]
                if len(acts) != len(set(acts)):
                    fail("trùng điểm tham quan", tag)
            if days <= d["days"][1]:
                empty = sum(not x["activities"] for x in plan[:max(1, days - 1)])    # sáng ngày về được để trống
                if empty:
                    fail("ngày trống trong số ngày hợp lý", "%s (%d ngày)" % (tag, empty))
for budget in (1_000_000, 2_000_000, 5_000_000, 10_000_000, 30_000_000):
    for days in (1, 2, 3, 5, 7, 10):
        n += 1
        r = kb.recommend(12, budget, days, 2, None, None, limit=5)
        if not r:
            fail("không gợi ý được nơi nào", "%d triệu %d ngày" % (budget / 1e6, days))
rows = kb.all_provinces(12)
if len(rows) != 34:
    fail("thiếu tỉnh", str(len(rows)))
print("%d tổ hợp, %.1f s" % (n, time.time() - t0))
for k, c in bad.items():
    print("LỖI %s: %d, vd. %s" % (k, c, " | ".join(ex[k][:6])))
print("ĐẠT" if not bad else "CHƯA ĐẠT")
