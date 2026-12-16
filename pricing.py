"""Mô hình chi phí chuyến đi (thay cho một con số cố định mỗi ngày).

  tổng = vé đường dài (theo nơi xuất phát + phương tiện)
       + phòng (theo mức, số đêm, số phòng, mùa, chỉ số giá của điểm đến)
       + ăn uống + đi lại tại chỗ + vé tham quan của đúng lịch trình + dự phòng 5%

Mọi khoản đều có khoảng [thấp, cao] và một giá trị điển hình. Đây là ƯỚC TÍNH: khung giá soạn theo mặt bằng
2026 (vé bay, xe khách đã đối chiếu vài tuyến), không phải giá bán thật tại thời điểm hỏi.
Quãng đường bộ lấy từ data/transport.json (OSRM / OpenStreetMap).
"""

import json
import math
import os

import config

TIERS = ["backpacker", "budget", "mid", "comfort", "luxury"]
TIER_VI = {"backpacker": "siêu tiết kiệm", "budget": "tiết kiệm", "mid": "trung bình", "comfort": "khá",
           "luxury": "cao cấp"}
TIER_STAY = {"backpacker": "giường tập thể / homestay chung", "budget": "nhà nghỉ, homestay riêng",
             "mid": "khách sạn 2-3 sao", "comfort": "khách sạn 3-4 sao", "luxury": "khách sạn, resort 4-5 sao"}

# Nghìn đồng. ROOM: một phòng 2 người / đêm (riêng backpacker: một giường / người / đêm).
ROOM = {"backpacker": (120, 190), "budget": (280, 420), "mid": (550, 900), "comfort": (1100, 1800),
        "luxury": (2400, 4500)}
FOOD = {"backpacker": (130, 190), "budget": (210, 300), "mid": (340, 500), "comfort": (580, 850),
        "luxury": (1100, 1900)}                          # / người / ngày
LOCAL = {"backpacker": (60, 100), "budget": (100, 160), "mid": (170, 280), "comfort": (320, 480),
         "luxury": (600, 1000)}                          # / người / ngày
SEASON_ROOM = {"peak": 1.3, "normal": 1.0, "low": 0.9}
SEASON_FARE = {"peak": 0.8, "normal": 0.45, "low": 0.3}  # vị trí trong khoảng giá vé đường dài
TIER_FARE = {"backpacker": -0.2, "budget": -0.1, "mid": 0.0, "comfort": 0.1, "luxury": 0.25}
# Giá trị quy đổi một giờ đi đường (nghìn đồng): mức càng cao càng ưu tiên đi nhanh.
HOUR_VALUE = {"backpacker": 20, "budget": 45, "mid": 100, "comfort": 220, "luxury": 450}
# Điểm có vé đắt hơn mức này thì không tự đưa vào lịch của mức đó (trừ điểm chính của nơi đến).
TICKET_CAP = {"backpacker": 200_000, "budget": 400_000, "mid": 1_100_000, "comfort": None, "luxury": None}

_T = {"ids": [], "km": [], "hours": []}
_p = os.path.join(config.DATA_DIR, "transport.json")
if os.path.exists(_p):
    with open(_p, encoding="utf-8") as _f:
        _T = json.load(_f)
_IX = {k: i for i, k in enumerate(_T["ids"])}

# mã: (nơi, lat, lon, các sân bay có đường bay thẳng). Lịch bay thay đổi theo mùa -> cần kiểm tra lại.
AIRPORTS = {
    "HAN": ("Hà Nội", 21.221, 105.807, {"SGN", "DAD"}), "SGN": ("TP.HCM", 10.819, 106.652, {"HAN", "DAD"}),
    "DAD": ("Đà Nẵng", 16.044, 108.199, {"HAN", "SGN"}), "HPH": ("Hải Phòng", 20.819, 106.725, {"SGN", "DAD"}),
    "VDO": ("Vân Đồn", 21.118, 107.414, {"SGN"}), "DIN": ("Điện Biên", 21.397, 103.008, {"HAN", "SGN"}),
    "THD": ("Thanh Hóa", 19.902, 105.468, {"SGN"}), "VII": ("Vinh", 18.737, 105.671, {"SGN"}),
    "VDH": ("Đồng Hới", 17.515, 106.590, {"HAN", "SGN"}), "HUI": ("Huế", 16.402, 107.703, {"HAN", "SGN"}),
    "VCL": ("Chu Lai", 15.403, 108.706, {"HAN", "SGN"}), "UIH": ("Quy Nhơn", 13.955, 109.042, {"HAN", "SGN"}),
    "TBB": ("Tuy Hòa", 13.050, 109.334, {"HAN", "SGN"}), "CXR": ("Nha Trang", 11.998, 109.219, {"HAN", "SGN", "HPH"}),
    "DLI": ("Đà Lạt", 11.750, 108.367, {"HAN", "SGN", "DAD"}),
    "BMV": ("Buôn Ma Thuột", 12.668, 108.120, {"HAN", "SGN", "DAD"}),
    "PXU": ("Pleiku", 14.005, 108.017, {"HAN", "SGN"}), "VCA": ("Cần Thơ", 10.085, 105.712, {"HAN", "DAD"}),
    "PQC": ("Phú Quốc", 10.170, 103.993, {"HAN", "SGN", "DAD", "HPH"}),
    "VCS": ("Côn Đảo", 8.732, 106.633, {"SGN", "HAN"}), "CAH": ("Cà Mau", 9.178, 105.178, {"SGN", "HAN"}),
    "VKG": ("Rạch Giá", 9.958, 105.132, {"SGN"}),
}
ISLAND_AIRPORT = {"PQC": "phu_quoc", "VCS": "con_dao"}

# Ga tàu gần điểm đến: (nhánh, km tính từ Hà Nội, km từ ga tới điểm đến)
RAIL = {
    "ha_noi": ("bn", 0, 0), "nam_dinh": ("bn", 87, 5), "ninh_binh": ("bn", 115, 8), "sam_son": ("bn", 175, 16),
    "vinh_cua_lo": ("bn", 319, 16), "phong_nha": ("bn", 522, 45), "quang_tri": ("bn", 622, 2),
    "hue": ("bn", 688, 2), "da_nang": ("bn", 791, 4), "hoi_an": ("bn", 791, 30), "quy_nhon": ("bn", 1096, 11),
    "tuy_hoa": ("bn", 1198, 2), "nha_trang": ("bn", 1315, 2), "ninh_chu": ("bn", 1408, 12),
    "mui_ne": ("bn", 1551, 22), "dong_nai": ("bn", 1697, 5), "ho_chi_minh": ("bn", 1726, 3),
    "hai_phong": ("hp", 102, 2), "sa_pa": ("lc", 294, 38), "bac_ha": ("lc", 294, 65),
}


def _km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def road(a, b):
    """(km, giờ ô tô) giữa hai điểm đến. Đảo: tính tới cảng đi tàu. Thiếu ma trận -> ước lượng."""
    if a["id"] == b["id"]:
        return 0, 0.0
    if a["id"] in _IX and b["id"] in _IX:
        i, j = _IX[a["id"]], _IX[b["id"]]
        return _T["km"][i][j], _T["hours"][i][j]
    d = _km(a["center"], b["center"]) * 1.35
    return round(d), round(d / 55, 1)


def _bus_fare(km):
    """Giá một chiều (nghìn đồng), càng xa mỗi km càng rẻ. Đối chiếu: HCM - Đà Lạt từ 400k, HN - Sa Pa 280-400k,
    Nha Trang - Cà Mau 470-970k (thường gặp 650k)."""
    a, b, c = min(km, 300), min(max(km - 300, 0), 600), max(km - 900, 0)
    return 40 + 0.85 * a + 0.55 * b + 0.4 * c, 70 + 1.2 * a + 0.9 * b + 0.55 * c


MOUNTAIN = {"Tây Bắc", "Đông Bắc", "Tây Nguyên"}          # đường đèo: xe khách chạy chậm hơn nhiều
EXPRESSWAY = {"sa_pa", "bac_ha", "ha_long", "yen_tu", "co_to", "binh_lieu", "lang_son", "thai_nguyen", "tuyen_quang",
              "ha_noi"}


def _bus_hours(a, b, km, h):
    slow = any(x.get("subregion") in MOUNTAIN and x["id"] not in EXPRESSWAY for x in (a, b))
    return max(h * 1.3, km / (46 if slow and km <= 600 else 58))


def _shuttle(km):
    return 20 + 1.5 * km


def transport_options(origin, dest, people=1):
    """Các cách đi từ origin tới dest: giá KHỨ HỒI / người (VND, [thấp, cao]) và giờ đi một chiều."""
    if origin["id"] == dest["id"]:
        return [{"mode": "local", "label": "ở ngay tại chỗ", "low": 0, "high": 0, "hours": 0.0}]
    km, h = road(origin, dest)
    ferry = [x["port"] for x in (origin, dest) if x.get("port")]
    f_lo, f_hi = sum(p["low"] for p in ferry), sum(p["high"] for p in ferry)
    f_h, f_lbl = 2.0 * len(ferry), "".join(" + " + p["desc"] for p in ferry)
    opts = []

    def add(mode, label, lo, hi, hours, with_ferry=True):
        if with_ferry:
            lo, hi, hours, label = lo + f_lo, hi + f_hi, hours + f_h, label + f_lbl
        opts.append({"mode": mode, "label": label, "low": int(round(lo * 2, -1)) * 1000,
                     "high": int(round(hi * 2, -1)) * 1000, "hours": round(hours, 1), "road_km": km})

    lo, hi = _bus_fare(km)
    bus_h = _bus_hours(origin, dest, km, h)
    add("bus", "xe khách" + (" giường nằm" if km > 250 else ""), lo, hi, bus_h)
    if km <= 350:
        add("limousine", "xe limousine", lo * 1.3, hi * 1.55, bus_h * 0.9)
        cars = math.ceil(people / 4)
        add("private", "xe riêng có tài xế", 7.0 * km * cars / people + 100, 10.0 * km * cars / people + 200, h * 1.15)
    if km <= 130 and not ferry:
        bikes = math.ceil(people / 2)
        add("motorbike", "xe máy tự chạy", 0.6 * km * bikes / people, 0.9 * km * bikes / people, km / 38)
    ra, rb = RAIL.get(origin["id"]), RAIL.get(dest["id"])
    if ra and rb:
        d = abs(ra[1] - rb[1]) if ra[0] == rb[0] else ra[1] + rb[1]
        if d >= 60:
            tr = _shuttle(ra[2]) + _shuttle(rb[2])
            add("train", "tàu hỏa", 50 + 0.6 * d + tr, 120 + 1.25 * d + tr, d / 50 + 0.5 + (ra[2] + rb[2]) / 40)
    fl = _flight(origin, dest)
    if fl:
        add("flight", fl["label"] + ("" if fl["on_island"] else f_lbl),
            fl["low"] + (0 if fl["on_island"] else f_lo), fl["high"] + (0 if fl["on_island"] else f_hi),
            fl["hours"] + (0 if fl["on_island"] else f_h), with_ferry=False)
    return opts


def _flight(origin, dest):
    best = None
    start = origin["center"]
    for a, (an, alat, alon, aroutes) in AIRPORTS.items():
        d1 = _km(start, (alat, alon))
        if d1 > 110 or (origin.get("port") and ISLAND_AIRPORT.get(a) != origin["id"]):
            continue
        for b, (bn, blat, blon, broutes) in AIRPORTS.items():
            if a == b or not (b in aroutes or a in broutes):
                continue
            isl = ISLAND_AIRPORT.get(b)
            if isl and isl != dest["id"]:
                continue
            port = dest.get("port")
            target = dest["center"] if isl or not port else (port["lat"], port["lon"])
            d2, air = _km(target, (blat, blon)), _km((alat, alon), (blat, blon))
            if d2 > 140 or air < 230:
                continue
            tr = _shuttle(d1 * 1.3) + _shuttle(d2 * 1.3)
            # Giá một chiều; khứ hồi HN-HCM điển hình ~3,5-4,5 triệu theo báo chí giữa 2026
            lo, hi = (1400 + 1.05 * air) / 2 + tr, (2300 + 1.95 * air) / 2 + tr
            c = {"low": lo, "high": hi, "hours": 1.0 + air / 750 + 2.0 + (d1 + d2) * 1.3 / 45,
                 "label": "máy bay %s - %s" % (an, bn), "on_island": bool(isl)}
            score = lo + hi + 200 * c["hours"]
            if best is None or score < best[0]:
                best = (score, c)
    return best[1] if best else None


def typical_fare(opt, season, tier):
    f = min(1.0, max(0.0, SEASON_FARE[season] + TIER_FARE[tier]))
    return opt["low"] + f * (opt["high"] - opt["low"])


def choose_transport(opts, season, tier, days=None):
    ban = {"backpacker": ("private", "limousine"), "budget": ("private", "motorbike"),
           "mid": ("private", "motorbike"), "comfort": ("motorbike",), "luxury": ("motorbike", "bus")}[tier]
    pool = [o for o in opts if o["mode"] not in ban] or opts
    if days:                                             # chuyến ngắn thì không ngồi xe cả ngày mỗi chiều
        pool = [o for o in pool if o["hours"] <= max(7.5, 4.2 * days)] or [min(opts, key=lambda o: o["hours"])]
    return min(pool, key=lambda o: typical_fare(o, season, tier) + 2000 * o["hours"] * HOUR_VALUE[tier])


def season_of(dest, month):
    if month and month in (dest.get("crowd_months") or []):
        return "peak"
    if month and month in dest["rainy_months"]:
        return "low"
    return "normal"


def _r(x, step=10_000):
    return int(round(x / step) * step)


def leg_cost(dest, days, nights, people, tier, tickets, month):
    """Chi phí tại chỗ của một chặng cho CẢ NHÓM: {khoản: (thấp, điển hình, cao)} (VND)."""
    ri, fi, li = dest["index"]
    s = SEASON_ROOM[season_of(dest, month)]
    units = people if tier == "backpacker" else math.ceil(people / 2)
    extra = 1.2 if tier == "luxury" else 1.0             # tour riêng, hướng dẫn
    out = {}
    for key, (lo, hi), mult in (("room", ROOM[tier], units * nights * ri * s), ("food", FOOD[tier], people * days * fi),
                                ("local", LOCAL[tier], people * days * li)):
        out[key] = (lo * mult * 1000, (lo + hi) / 2 * mult * 1000, hi * mult * 1000)
    t = tickets * people * extra
    out["tickets"] = (t * 0.9, t, t * 1.15)
    return out


def top_tiers(dests):
    """Các mức có thật ở mọi chặng (nơi nhỏ không có khách sạn cao cấp)."""
    n = min(TIERS.index(d.get("top", "luxury")) for d in dests)
    return TIERS[:n + 1]


def estimate(route, people, origin, month, tickets_of, style=None, budget_vnd=None):
    """route: [(dest, số ngày)]; tickets_of(tier) -> [vé tham quan / người của từng chặng]."""
    dests = [d for d, _ in route]
    days = sum(n for _, n in route)
    tiers = top_tiers(dests)
    season = season_of(dests[0], month)
    go = transport_options(origin, dests[0], people)
    back = transport_options(origin, dests[-1], people) if len(dests) > 1 else go

    def calc(tier):
        comp = {k: [0.0, 0.0, 0.0] for k in ("transport", "room", "food", "local", "tickets", "reserve")}
        o1, o2 = choose_transport(go, season, tier, days), choose_transport(back, season, tier, days)
        for o in (o1, o2):                                 # mỗi đầu một nửa vé khứ hồi
            for i, v in enumerate((o["low"], typical_fare(o, season, tier), o["high"])):
                comp["transport"][i] += v / 2 * people
        for (a, _), (b, _) in zip(route, route[1:]):       # chuyển chặng
            hop = choose_transport([o for o in transport_options(a, b, people) if o["mode"] != "motorbike"], season, tier)
            for i, v in enumerate((hop["low"], typical_fare(hop, season, tier), hop["high"])):
                comp["transport"][i] += v / 2 * people
        for n, ((d, nd), tk) in enumerate(zip(route, tickets_of(tier))):
            nights = nd - 1 if n == len(route) - 1 else nd
            for k, v in leg_cost(d, nd, nights, people, tier, tk, month).items():
                for i in range(3):
                    comp[k][i] += v[i]
        for i in range(3):
            comp["reserve"][i] = 0.05 * sum(comp[k][i] for k in ("room", "food", "local", "tickets"))
        typ = {k: _r(v[1]) for k, v in comp.items()}
        return {"total": sum(typ.values()), "low": _r(sum(v[0] for v in comp.values()), 50_000),
                "high": _r(sum(v[2] for v in comp.values()), 50_000), "parts": typ, "go": o1, "back": o2}

    res = {t: calc(t) for t in tiers}
    asked, note = style, None
    if style and style not in tiers:
        style = tiers[-1]
        note = "%s gần như chưa có nơi ở mức %s, nên tính theo mức cao nhất hiện có" % (
            " / ".join(d["name"] for d in dests if TIERS.index(d.get("top", "luxury")) < TIERS.index(asked)),
            TIER_VI[asked])
    if not style:
        style = "mid" if "mid" in tiers else tiers[-1]
        if budget_vnd:                                     # mức cao nhất còn vừa ngân sách
            style = next((t for t in reversed(tiers) if res[t]["total"] <= budget_vnd), tiers[0])
    c = res[style]
    ground = c["total"] - c["parts"]["transport"]
    out = {"style": style, "style_vi": TIER_VI[style], "stay": TIER_STAY[style], "days": days, "nights": days - 1,
           "people": people, "rooms": people if style == "backpacker" else math.ceil(people / 2),
           "month": month, "season": season, "origin": origin["id"], "origin_name": origin["name"],
           "total_vnd": c["total"], "range_vnd": [c["low"], c["high"]], "breakdown_vnd": c["parts"],
           "per_person_vnd": _r(c["total"] / people),
           "per_day_per_person_vnd": _r(ground / days / people),
           "transport_round_trip_vnd": _r(c["parts"]["transport"] / people),
           "transport": {"mode": c["go"]["mode"], "label": c["go"]["label"], "hours": c["go"]["hours"],
                         "road_km": c["go"].get("road_km")},
           "transport_back": {"mode": c["back"]["mode"], "label": c["back"]["label"], "hours": c["back"]["hours"]},
           "transport_options": [{"mode": o["mode"], "label": o["label"], "hours": o["hours"],
                                  "round_trip_vnd": [o["low"], o["high"]]} for o in go],
           "all_styles_vnd": {t: res[t]["total"] for t in tiers}}
    if note:
        out["style_note"] = note
    if budget_vnd:
        out.update(budget_vnd=budget_vnd, within_budget=c["total"] <= budget_vnd,
                   remaining_vnd=budget_vnd - c["total"])
    return out
