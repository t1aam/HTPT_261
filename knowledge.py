"""Knowledge riêng của Travel Agent + phần "hiểu câu hỏi" kiểu rule-based.

Đây là phần agent khác KHÔNG có: dữ liệu điểm đến, khí hậu theo tháng, chi phí.
"""

import difflib
import json
import math
import os
import re
import unicodedata

import config
import places
import pricing

with open(os.path.join(config.DATA_DIR, "destinations.json"), encoding="utf-8") as _f:
    _KB = json.load(_f)
DESTINATIONS = _KB["destinations"]
KB_VERSION = _KB["_meta"]["version"]

# Dữ liệu không gian + vibe (v2): zone, tọa độ, khung giờ hợp lý, vibe, lễ hội theo tháng.
_GEO_PATH = os.path.join(config.DATA_DIR, "destinations_geo.json")
if os.path.exists(_GEO_PATH):
    with open(_GEO_PATH, encoding="utf-8") as _f:
        _GEO = json.load(_f)
    KB_VERSION = "%s+geo%s" % (KB_VERSION, _GEO["_meta"]["version"])
    for _d in DESTINATIONS:
        _g = _GEO["destinations"].get(_d["id"], {})
        for _k in ("vibe", "crowd_months", "events", "monthly_event", "getting_around", "day_trips"):
            if _k in _g:
                _d[_k] = _g[_k]
        for _a in _d["attractions"]:
            _a.update(_g.get("attractions", {}).get(_a["name"], {}))


def _load(name):
    path = os.path.join(config.DATA_DIR, name)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# Mở rộng 34 tỉnh thành (data_build/build_places.py): 59 điểm mới + trường bổ sung cho 10 điểm cũ.
_OLD = _load("destinations_old.json").get("destinations", {})
_VN = _load("destinations_vn.json")
PROVINCES = _load("provinces.json").get("provinces", [])
CLIMATE = _load("climate.json").get("temp_c", {})
# 10 điểm model NLU (travel-qwen-v2) đã được train: prompt NLU giữ đúng danh sách này (xem nlu_text).
NLU_IDS = [d["id"] for d in DESTINATIONS]
for _d in DESTINATIONS:
    _x = _OLD.get(_d["id"], {})
    for _k in ("province", "subregion", "days", "index", "top", "names", "tags", "center", "port"):
        if _k in _x:
            _d[_k] = _x[_k]
    _d.setdefault("days", [1, 3, 5])
    _d.setdefault("index", [1.0, 1.0, 1.0])
    for _a in _d["attractions"]:
        _a["ticket_vnd"] = _x.get("tickets", {}).get(_a["name"], 0)
    _d["attractions"] = _d["attractions"] + _x.get("more", [])
    _d["foods"] = _d["foods"] + [_f for _f in _x.get("more_foods", []) if _f not in _d["foods"]]
    _d["day_trips"] = _x.get("day_trips") or _d.get("day_trips", [])
if _VN:
    DESTINATIONS += _VN["destinations"]
    KB_VERSION += "+vn%s" % _VN["_meta"]["version"]
_BY_ID = {d["id"]: d for d in DESTINATIONS}
_PROV = {p["id"]: p for p in PROVINCES}

STYLES = pricing.TIERS
STYLE_VI = pricing.TIER_VI
# Độ phổ biến (3 = ai cũng biết, 2 = khá quen): ưu tiên nhẹ khi gợi ý, không loại nơi ít người biết.
FAME = {**{k: 3 for k in NLU_IDS}, **{k: 3 for k in ("ninh_binh", "ha_giang", "quy_nhon", "mui_ne", "can_tho", "phong_nha",
                                                    "vung_tau", "con_dao", "cat_ba", "moc_chau")},
        **{k: 2 for k in ("hai_phong", "cao_bang", "mu_cang_chai", "mai_chau", "tam_dao", "pu_luong", "ly_son",
                          "mang_den", "pleiku", "tuy_hoa", "buon_ma_thuot", "ninh_chu", "chau_doc", "co_to", "sa_dec",
                          "ta_xua", "ca_mau", "ben_tre", "phu_quy", "tay_ninh", "yen_tu", "lang_son", "dien_bien")}}


def norm(text):
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text.lower()).strip()


# ------------------------------------------------------------------ địa danh
FINDER = places.Finder()
for _p in PROVINCES:                                   # tên tỉnh mới -> điểm đến chính của tỉnh
    if not any(_p["name"].lower() == n.rstrip("~!").lower() for d in DESTINATIONS for n in d.get("names", [])):
        FINDER.add(_p["name"], _p["main"])
for _d in DESTINATIONS:
    for _n in (_d.get("names") or []) + [_d["name"]]:
        FINDER.add(_n, _d["id"])
    if not _d.get("names"):
        for _n in _d["aliases"]:
            FINDER.add(_n, _d["id"])
# tên tỉnh (mới hoặc cũ) -> tỉnh hiện nay, để biết người dùng đang hỏi cả tỉnh hay một điểm
_PROV_NAMES = {}
for _p in PROVINCES:
    for _n in [_p["name"]] + _p["merged_from"]:
        _PROV_NAMES.setdefault(norm(_n), _p["id"])


ALL_NAMES = sorted({n.rstrip("~!") for d in DESTINATIONS for n in (d.get("names") or []) + [d["name"]]}
                   | {x for p in PROVINCES for x in [p["name"]] + p["merged_from"]})


def find_places(text):
    """(nơi xuất phát hoặc None, [điểm đến theo thứ tự], tỉnh được hỏi đích danh hoặc None)."""
    origin, dests, prov = None, [], None
    for did, is_origin, span in FINDER.find(text):
        if is_origin and origin is None:
            origin = _BY_ID[did]
        else:
            dests.append(_BY_ID[did])
            prov = prov or _PROV_NAMES.get(norm(span))
    return origin, dests, prov


def find_destination(text):
    _, dests, _ = find_places(text)
    return dests[0] if dests else None


def get_destination(name_or_id):
    if name_or_id in _BY_ID:
        return _BY_ID[name_or_id]
    if name_or_id in _PROV:
        return _BY_ID[_PROV[name_or_id]["main"]]
    hits = FINDER.find(name_or_id or "")
    return _BY_ID[hits[0][0]] if hits else None


def nlu_text(text):
    """Model NLU chỉ học 10 điểm cũ. Thay tên nơi mới bằng nơi cũ ("đi Măng Đen 3 ngày" -> "đi Đà Lạt 3 ngày")
    để câu vẫn giống dữ liệu đã train; điểm đến thật do find_places() xác định, không lấy từ model."""
    for did, is_origin, span in FINDER.find(text):
        if did not in NLU_IDS:
            pat = r"\W+".join(re.escape(w) for w in span.split())
            text = re.sub(pat, "Hà Nội" if is_origin else "Đà Lạt", text, count=1, flags=re.I)
    return text


def province_of(dest):
    return _PROV.get(dest.get("province"))


def siblings(dest):
    """Các điểm đến khác trong cùng tỉnh (sau sáp nhập)."""
    p = province_of(dest)
    return [_BY_ID[i] for i in p["destinations"] if i != dest["id"]] if p else []


COUPLE = re.compile(r"\b(nguoi yeu|ban gai|ban trai|vo chong|hai vo chong|cap doi|honeymoon|trang mat|"
                    r"voi vo|voi chong|voi ny|di cung ny|2 dua|hai dua|hai nguoi)\b")


def implied_people(t):
    """Số người suy ra từ ngữ cảnh khi câu không ghi số (đã norm): đi với người yêu / vợ chồng -> 2."""
    return 2 if COUPLE.search(t) else None


STYLE_WORDS = [
    ("luxury", r"\b(sang chanh|sang trong|cao cap|luxury|xin|xin so|5 sao|nam sao|hang sang)\b"),
    ("comfort", r"\b(4 sao|thoai mai|muc kha|kha gia|tien nghi)\b"),
    ("backpacker", r"\b(sieu re|sieu tiet kiem|bui|phuot|dorm|giuong tap the|re nhat|backpack\w*)\b"),
    ("budget", r"\b(tiet kiem|gia re|re thoi|sinh vien|binh dan|it tien|re tien|re)\b"),
    ("mid", r"\b(3 sao|tam trung|trung binh|vua phai)\b"),
]
TAG_WORDS = [
    ("biển", r"\b(bien|tam bien|bai tam|bai bien)\b"), ("đảo", r"\b(dao|hon dao)\b"), ("núi", r"\b(nui|deo|doi nui)\b"),
    ("săn mây", r"\bsan may\b|\bbien may\b"), ("ruộng bậc thang", r"ruong bac thang|lua chin|mua vang"),
    ("thác", r"\bthac\b"), ("hang động", r"hang dong|\bdong\b(?= (?:dep|thach))|tham hiem"), ("hồ", r"\bho nuoc\b|\bven ho\b"),
    ("sông nước", r"song nuoc|cho noi|mien tay|cheo xuong"), ("miệt vườn", r"miet vuon|vuon trai cay|trai cay"),
    ("rừng", r"\brung\b|vuon quoc gia"), ("trekking", r"trekking|leo nui|\btrek\b"),
    ("lịch sử", r"lich su|di tich|chien truong|ve nguon"), ("tâm linh", r"tam linh|di chua|\bchua\b|hanh huong|le chua|cau an"),
    ("ẩm thực", r"am thuc|an uong|food ?tour|an ngon|an sap|do an"), ("nghỉ dưỡng", r"nghi duong|resort|thu gian|chua lanh"),
    ("gia đình", r"gia dinh|tre em|tre nho|con nho|ca nha|bo me|nguoi gia"), ("cặp đôi", r"nguoi yeu|cap doi|lang man|trang mat|ban gai|ban trai|hen ho"),
    ("văn hóa", r"van hoa|le hoi|truyen thong"), ("bản làng", r"ban lang|dan toc|vung cao"), ("hoa", r"mua hoa|ngam hoa|vuon hoa|lang hoa|tam giac mach|da quy"),
    ("khí hậu mát", r"mat me|tranh nong|se lanh|khi hau mat"), ("phượt", r"\bphuot\b|chay xe may"), ("cắm trại", r"cam trai|camping"),
    ("phố cổ", r"pho co"), ("làng nghề", r"lang nghe"), ("đồi chè", r"doi che"), ("mua sắm", r"mua sam"),
]
REGION_WORDS = [
    ("Tây Bắc", r"tay bac"), ("Đông Bắc", r"dong bac"), ("Tây Nguyên", r"tay nguyen"), ("Miền Tây", r"mien tay|dong bang song cuu long"),
    ("Đông Nam Bộ", r"dong nam bo"), ("Bắc", r"mien bac|ngoai bac|phia bac"), ("Trung", r"mien trung"), ("Nam", r"mien nam|trong nam|phia nam"),
]
LIST_ALL = re.compile(r"(34|63|tat ca|toan bo|cac|moi|danh sach|tung) (cac )?tinh( thanh)?\b|34 tinh|khap viet nam")


# Tuyến đi vòng theo vùng: (thứ tự trên đường, thứ tự ưu tiên khi ít ngày). Chuyến ngắn thì bỏ bớt chặng.
TOURS = {
    "xuyên Việt": (["ninh_binh", "phong_nha", "hue", "da_nang", "hoi_an", "quy_nhon", "nha_trang", "da_lat", "ho_chi_minh"],
                   ["ho_chi_minh", "hue", "hoi_an", "ninh_binh", "nha_trang", "da_lat", "phong_nha", "da_nang", "quy_nhon"]),
    "Tây Bắc": (["moc_chau", "dien_bien", "lai_chau", "sa_pa"], ["sa_pa", "moc_chau", "dien_bien", "lai_chau"]),
    "Đông Bắc": (["ha_giang", "cao_bang", "ba_be", "lang_son"], ["ha_giang", "cao_bang", "ba_be", "lang_son"]),
    "Trung": (["phong_nha", "hue", "da_nang", "hoi_an", "quy_nhon", "nha_trang"],
              ["da_nang", "hue", "hoi_an", "phong_nha", "quy_nhon", "nha_trang"]),
    "Tây Nguyên": (["mang_den", "pleiku", "buon_ma_thuot", "da_lat"], ["da_lat", "buon_ma_thuot", "pleiku", "mang_den"]),
    "Miền Tây": (["ben_tre", "sa_dec", "chau_doc", "can_tho", "ca_mau"], ["can_tho", "ben_tre", "chau_doc", "ca_mau", "sa_dec"]),
}
CROSS_VN = re.compile(r"xuyen viet|doc (dat nuoc|viet nam|chieu dai)|(tu )?bac (vao|toi|den|chi) nam|nam ra bac")
# Nơi ở nước ngoài hay được hỏi: nói thẳng là chưa có dữ liệu, không lẳng lặng gợi ý nơi khác
FOREIGN = re.compile(r"\b(paris|london|tokyo|osaka|kyoto|seoul|busan|jeju|bangkok|phuket|pattaya|chiang mai|singapore|"
                     r"bali|kuala lumpur|dubai|new york|sydney|bac kinh|thuong hai|hong kong|dai loan|nhat ban|han quoc|"
                     r"thai lan|trung quoc|malaysia|indonesia|campuchia|chau au|nuoc ngoai)\b")
FOREIGN_VI = {"bac kinh": "Bắc Kinh", "thuong hai": "Thượng Hải", "dai loan": "Đài Loan", "nhat ban": "Nhật Bản",
              "han quoc": "Hàn Quốc", "thai lan": "Thái Lan", "trung quoc": "Trung Quốc", "chau au": "châu Âu",
              "nuoc ngoai": "nước ngoài"}
ASK_WHERE = re.compile(r"di dau|noi nao|cho nao|goi y|nen di\b|dia diem nao|diem nao|choi dau")


def tour_stops(name, days, origin=None):
    """Chọn các chặng của một tuyến vùng cho vừa số ngày, giữ đúng thứ tự trên đường."""
    order, prio = TOURS[name]
    order, prio = list(order), list(prio)
    if name == "xuyên Việt" and origin in _BY_ID and _BY_ID[origin]["center"][0] < 14:     # đi từ miền Nam ra
        order = ["ha_noi" if x == "ho_chi_minh" else x for x in order]
        order = [x for x in order if x != "ha_noi"][::-1] + ["ha_noi"]
        prio = ["ha_noi" if x == "ho_chi_minh" else x for x in prio]
    pick, need = [], 0
    for i in prio:
        if i != origin and need + _BY_ID[i]["days"][0] <= days and len(pick) < max(2, math.ceil(days / 2)):
            pick.append(i)
            need += _BY_ID[i]["days"][0]
    return [i for i in order if i in pick]


def parse_style(t):
    return next((k for k, pat in STYLE_WORDS if re.search(pat, t)), None)


def parse_budget(t):
    """Ngân sách VND từ câu đã norm: '5 triệu', '5tr', '1tr5', '2 triệu rưỡi', '800k', '3.000.000'."""
    m = re.search(r"(\d+)\s*(?:trieu|tr)\s*(\d)\b(?!\s*(?:nguoi|ngay|dem))", t)
    if m:
        return int(m.group(1)) * 1_000_000 + int(m.group(2)) * 100_000
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(trieu|tr|m\b|cu)\b(\s*ruoi)?", t)
    if m:
        return int((float(m.group(1).replace(",", ".")) + (0.5 if m.group(3) else 0)) * 1_000_000)
    m = re.search(r"(\d{3,})\s*(k|nghin|ngan)\b", t)
    if m:
        return int(m.group(1)) * 1000
    m = re.search(r"(\d{6,})\s*(d|vnd|dong)?", t.replace(".", ""))
    return int(m.group(1)) if m else None


def parse_days(t):
    """Số ngày: '3 ngày 2 đêm', '2 đêm' (= 3 ngày), 'cuối tuần' (2), '1 tuần' (7), 'đi trong ngày' (1)."""
    m = re.search(r"(\d+)\s*(ngay|day|hom|n(?=\d+d\b))", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*dem\b", t)
    if m:
        return int(m.group(1)) + 1
    m = re.search(r"(\d+|mot|hai|nua)\s*tuan\b", t)
    if m:
        return min(14, {"mot": 7, "hai": 14, "nua": 4}.get(m.group(1)) or int(m.group(1)) * 7)
    if re.search(r"cuoi tuan", t):
        return 2
    if re.search(r"(trong|di ve trong|1|mot) ngay\b|sang di (chieu|toi) ve", t):
        return 1
    return None


def parse_text(text):
    """Trích intent + tham số từ câu tiếng Việt tự do (không cần LLM)."""
    t = norm(text)
    out = {}
    origin, dests, prov = find_places(text)
    if origin:
        out["origin"] = origin["id"]
    if dests:
        out["destination"] = dests[0]["id"]
        if len(dests) > 1:
            out["stops"] = [d["id"] for d in dests[:5]]
        if prov:
            out["province"] = prov
    if parse_days(t):
        out["days"] = parse_days(t)
    if parse_budget(t):
        out["budget_vnd"] = parse_budget(t)
    m = re.search(r"thang\s*(\d{1,2})", t)
    if m and 1 <= int(m.group(1)) <= 12:
        out["month"] = int(m.group(1))
    m = re.search(r"(\d+)\s*(nguoi|nguoi lon|pax|dua|ban)\b", t)
    if m and int(m.group(1)) > 0:
        out["people"] = int(m.group(1))
    elif implied_people(t):
        out["people"] = implied_people(t)
    if "budget_vnd" in out and re.search(r"(/|moi |mot |tren |1 )\s*(dau )?(nguoi|dua)\b", t) and out.get("people", 1) > 1:
        out["budget_vnd"] *= out["people"]              # "5 triệu mỗi người" -> ngân sách cả nhóm
    if parse_style(t):
        out["style"] = parse_style(t)
    m = FOREIGN.search(t)
    if m and not dests:
        out["foreign"] = FOREIGN_VI.get(m.group(1), m.group(1).title())
    tags = [k for k, pat in TAG_WORDS if re.search(pat, t)]
    low = unicodedata.normalize("NFC", (text or "").lower())
    if "đảo" not in low and "đảo" in tags and re.search(r"[à-ỹ]", low):
        tags.remove("đảo")                              # "dạo", "đạo"
    if tags:
        out["tags"] = tags
    region = next((k for k, pat in REGION_WORDS if re.search(pat, t)), None)
    if region:
        out["region"] = region
    if re.search(r"\bấm\b|ấm áp|tránh rét|tránh lạnh", low) or re.search(r"cho am\b|am ap|tranh ret", t):
        out["climate"] = "warm"
    elif re.search(r"\bmát\b|mát mẻ|se lạnh|tránh nóng|lạnh", low) or re.search(r"tranh nong|mat me|se lanh", t):
        out["climate"] = "cool"
    tour = "xuyên Việt" if CROSS_VN.search(t) else region if region in TOURS else None
    if tour and "destination" not in out and not LIST_ALL.search(t) and not ASK_WHERE.search(t):
        loop = tour == "xuyên Việt" or re.search(r"\bvong\b|cung duong|\btour\b|kham pha|di het|xuyen", t)
        days = out.get("days") or ((14 if tour == "xuyên Việt" else 6) if loop else 0)
        stops = tour_stops(tour, min(days, 14), out.get("origin")) if days >= 4 else []
        if len(stops) > 1:
            out.update(destination=stops[0], stops=stops, days=days, tour=tour)
    if LIST_ALL.search(t) and "destination" not in out:
        out["list_all"] = True

    intent, confident = keyword_intent(t, out)
    return intent, out


def keyword_intent(t, slots):
    """Trả (intent, confident). confident=True khi bắt được từ khóa rõ ràng."""
    if any(w in t for w in ("chi phi", "bao nhieu tien", "het bao nhieu", "ton bao nhieu", "du toan")):
        return "travel_budget_estimate", True
    if (any(w in t for w in ("goi y", "nen di dau", "di dau", "recommend", "di choi dau", "choi o dau"))
            or slots.get("list_all")) and "destination" not in slots:
        return "recommend_destination", True
    if any(w in t for w in ("lich trinh", "ke hoach", "plan")):
        return "travel_plan", True
    if "days" in slots:
        return "travel_plan", False
    if "destination" in slots:
        return "destination_info", False
    if not slots and not any(w in t for w in TRAVEL_WORDS):
        return "out_of_scope", False
    return "recommend_destination", False


TRAVEL_WORDS = ("du lich", "di choi", "di dau", "chuyen di", "nghi duong", "phuot", "tour", "bien", "nui",
                "dao", "khach san", "resort", "homestay", "lich trinh", "ke hoach", "plan", "an gi",
                "choi gi", "dac san", "may bay", "trip", "travel", "tham quan", "check in", "nghi le")


def ground_llm_slots(text, intent, slots):
    """Chống LLM nhỏ bịa tham số: số nào không có trong câu hỏi thì bỏ;
    từ khóa rõ ràng thì intent theo rule."""
    t = norm(text)
    nums = set(re.findall(r"\d+(?:[.,]\d+)?", t))
    plain = {n.replace(",", ".") for n in nums}
    clean = {}
    for k, v in slots.items():
        if k in ("days", "month", "people") and str(v) not in plain:
            continue
        if k == "budget_vnd" and not ({str(v), ("%g" % (v / 1_000_000))} & plain
                                      or str(v) in t.replace(".", "")):
            continue
        clean[k] = v
    if "people" not in clean and implied_people(t):
        clean["people"] = implied_people(t)
    kw_intent, confident = keyword_intent(t, clean)
    return (kw_intent if confident else intent), clean


def _typo_of(text, dest):
    """Câu có cụm từ gần giống tên nơi đến không ("da lta", "nha trnag") -> LLM sửa lỗi gõ, chấp nhận."""
    w = re.findall(r"[a-z0-9]+", norm(text))
    for name in dest["aliases"]:
        n = len(name.split())
        for k in (n, max(1, n - 1)):
            if any(difflib.SequenceMatcher(None, name.replace(" ", ""), "".join(w[i:i + k])).ratio() >= 0.75
                   for i in range(len(w) - k + 1)):
                return True
    return False


def merge_slots(text, llm_slots, rule_slots):
    """Gộp tham số từ LLM và từ luật. Địa danh, mức chi tiêu lấy theo luật (kho có 69 nơi, LLM chỉ học 10)."""
    out = dict(llm_slots)
    if rule_slots.get("destination"):
        out["destination"] = rule_slots["destination"]
        out.pop("other_place", None)
    elif out.get("destination") and (out["destination"] == rule_slots.get("origin") or nlu_text(text) != text
                                     or not _typo_of(text, _BY_ID[out["destination"]])):
        out.pop("destination")                          # LLM lấy nhầm nơi xuất phát / tên thay thế / tự bịa nơi đến
    if "style" not in rule_slots:
        out.pop("style", None)
    for k, v in rule_slots.items():
        if k in ("style", "budget_vnd", "stops", "origin", "tags", "region", "tour", "foreign"):
            out[k] = v
        else:
            out.setdefault(k, v)
    return out


def merge_gemini(intent, slots, rule_slots):
    """Gộp khi Gemini đọc hiểu: Gemini biết đủ 69 nơi nên được ưu tiên; luật bù phần Gemini để trống."""
    out = dict(slots)
    start = rule_slots.get("origin")
    if start and "origin" not in out and start in (out.get("stops") or []):   # "từ Huế đi Đà Nẵng rồi Hội An"
        rest = [x for x in out["stops"] if x != start]
        out.update(origin=start, destination=rest[0], stops=rest)
        if len(rest) < 2:
            out.pop("stops")
    for k in ("tags", "region", "climate", "list_all", "foreign", "province", "days", "month", "people", "style"):
        if k in rule_slots:
            out.setdefault(k, rule_slots[k])
    if "budget_vnd" in rule_slots:
        same = out.get("budget_vnd") in (None, rule_slots["budget_vnd"])
        out["budget_vnd"] = rule_slots["budget_vnd"] if same else out["budget_vnd"]
    if rule_slots.get("tour") and "destination" not in out:
        out.pop("other_place", None)                        # Gemini coi "xuyên Việt" là một nơi lạ
    if "destination" not in out and "other_place" not in out:
        if rule_slots.get("tour"):                          # "xuyên Việt 14 ngày", "vòng Tây Bắc"
            for k in ("tour", "destination", "stops", "days"):
                out[k] = rule_slots[k]
        elif (intent not in ("recommend_destination", "clarify", "out_of_scope")
              and rule_slots.get("destination") not in (None, out.get("origin"))):
            out["destination"] = rule_slots["destination"]
    if "origin" not in out and rule_slots.get("origin") != out.get("destination") and rule_slots.get("origin"):
        out["origin"] = rule_slots["origin"]
    if out.get("destination") and out["destination"] == out.get("origin"):
        out.pop("origin")
    if out.get("destination"):
        out.pop("foreign", None)
    if out.get("province") and out["province"] != _BY_ID.get(out.get("destination"), {}).get("province"):
        out.pop("province")
    if rule_slots.get("tour") and out.get("destination"):
        intent = intent if intent == "travel_budget_estimate" else "travel_plan"
    return intent, out


# ------------------------------------------------------------------ nghiệp vụ
def destination_info(dest, month=None):
    info = {k: dest[k] for k in ("name", "region", "climate", "best_months", "rainy_months",
                                 "foods", "tips")}
    info["attractions"] = [a["name"] for a in dest["attractions"]]
    info["attraction_vibes"] = {a["name"]: a.get("vibe", []) for a in dest["attractions"]}
    info.update(travel_context(dest, month))
    info["daily_cost_vnd"] = daily_cost(dest)
    info["suggested_days"] = dest["days"]
    info["subregion"], info["tags"] = dest.get("subregion"), dest.get("tags", [])
    p = province_of(dest)
    if p:
        info["province"] = {"name": p["name"], "merged_from": p["merged_from"],
                            "other_destinations": [d["name"] for d in siblings(dest)]}
    info["cost_example"] = cost_example(dest, month)
    if month:
        info["month_assessment"] = month_assessment(dest, month)
    return info


def temp_of(dest, month):
    t = CLIMATE.get(dest["id"])
    return t[month - 1] if t and month else None


def month_assessment(dest, month):
    t = temp_of(dest, month)
    extra = " (thời tiết trung bình khoảng %d°C)" % t if t is not None else ""
    if month in dest["best_months"]:
        return "Tháng %d là thời điểm đẹp để đi %s%s." % (month, dest["name"], extra)
    if month in dest["rainy_months"]:
        return "Tháng %d là mùa mưa ở %s%s - nên ưu tiên hoạt động trong nhà." % (month, dest["name"], extra)
    return "Tháng %d thời tiết ở %s ở mức chấp nhận được%s." % (month, dest["name"], extra)


# ------------------------------------------------------------------ chi phí + chuyến nhiều chặng
MAX_DAYS = 14


def default_origin(dest):
    """Người hỏi không nói đi từ đâu: lấy config.DEFAULT_ORIGIN; trùng điểm đến thì lấy TP.HCM / Hà Nội."""
    o = _BY_ID.get(config.DEFAULT_ORIGIN) or _BY_ID["ha_noi"]
    if o["id"] == dest["id"]:
        o = _BY_ID["ho_chi_minh" if dest["id"] != "ho_chi_minh" else "ha_noi"]
    return o


def plan_route(dest, days, stops=None, month=None, avoid=None):
    """Chia số ngày cho các chặng -> [(điểm đến, số ngày)].
      * người dùng nêu nhiều nơi       -> đi đúng các nơi đó, chia ngày theo số ngày hợp lý của từng nơi
      * chuyến dài hơn mức tối đa của nơi đến -> ghép thêm nơi lân cận (đường bộ <= 230 km), tối đa 5 chặng"""
    days = max(1, min(int(days), MAX_DAYS))
    if stops and len(stops) > 1:
        ds = [_BY_ID[i] for i in stops if i in _BY_ID][:max(1, days)]
        alloc = [1] * len(ds)
        while sum(alloc) < days:                        # cho thêm ngày vào nơi đang thiếu nhất so với mức hợp lý
            i = min(range(len(ds)), key=lambda i: alloc[i] / ds[i]["days"][1])
            alloc[i] += 1
        return list(zip(ds, alloc))
    if days <= dest["days"][2]:
        return [(dest, days)]
    stay = dest["days"][2] if days - dest["days"][2] >= 2 else dest["days"][1]    # nơi được hỏi thì ở lâu nhất có thể
    route, left = [[dest, stay]], days - stay
    while left > 0 and len(route) < 5:
        here, used = route[-1][0], {d["id"] for d, _ in route} | {avoid}
        best = None
        for c in DESTINATIONS:
            if c["id"] in used or c.get("port") or c["days"][0] > left:
                continue
            km_, h = pricing.road(here, c)
            if not 0 < km_ <= 230 or h > 5:
                continue
            # gần, nổi tiếng, không mưa, và không quá xa điểm đầu (đỡ phải vòng về)
            score = (km_ + 0.25 * pricing.road(dest, c)[0] - 35 * FAME.get(c["id"], 1)
                     + (80 if month in c["rainy_months"] else 0))
            if best is None or score < best[0]:
                best = (score, c)
        if not best:
            break
        n = min(left, best[1]["days"][1])
        route.append([best[1], n])
        left -= n
    i = 0
    while left > 0:                                     # còn dư ngày -> ở lại lâu hơn, trải đều
        route[i % len(route)][1] += 1
        left -= 1
        i += 1
    if len(route) > 1 and route[-1][1] == 1:            # chặng cuối 1 ngày thì chỉ kịp đi về -> dồn lại
        k = max(range(len(route) - 1), key=lambda j: route[j][1])
        if route[k][1] > 1:
            route[k][1] -= 1
            route[-1][1] += 1
    return [tuple(x) for x in route]


def build_trip(route, rainy, cap=None):
    """Ghép lịch trình các chặng. rainy: bool hoặc danh sách theo chặng. Trả (các ngày, tiền vé / người từng chặng)."""
    plan, tickets = [], []
    for i, (d, n) in enumerate(route):
        r = rainy[i] if isinstance(rainy, (list, tuple)) else rainy
        leg = build_itinerary(d, n, r, first=i == 0, last=i == len(route) - 1, cap=cap)
        price = {a["name"]: a.get("ticket_vnd", 0) for a in d["attractions"]}
        tickets.append(sum(price.get(x, 0) for day in leg for x in day["activities"]))
        base = plan[-1]["day"] if plan else 0
        for k, day in enumerate(leg):
            day["day"] = base + k + 1
            day["stop"] = d["name"]
        if i:
            km_, h = pricing.road(route[i - 1][0], d)
            far = h > 5.5                                    # xa quá thì đi đêm, sáng tới nơi mới kịp chơi buổi chiều
            leg[0]["note"] = "%s %s - %s (~%d km)" % ("Đi xe/tàu đêm hôm trước" if far else "Sáng di chuyển",
                                                      route[i - 1][0]["name"], d["name"], km_)
        plan += leg
    return plan, tickets


def estimate_budget(dest, days, people=1, style=None, budget_vnd=None, month=None, origin=None, stops=None):
    people = max(1, int(people or 1))
    org = get_destination(origin) if origin else None
    route = plan_route(dest, days, stops, month, (org or default_origin(dest))["id"])
    memo = {}

    def tickets_of(tier):
        if tier not in memo:
            memo[tier] = build_trip(route, False, pricing.TICKET_CAP[tier])[1]
        return memo[tier]

    if style not in pricing.TIERS:
        style = None
    res = pricing.estimate(route, people, org or default_origin(route[0][0]), month, tickets_of, style, budget_vnd)
    res["origin_assumed"] = org is None
    res["route"] = [{"id": d["id"], "name": d["name"], "days": n} for d, n in route]
    if org is None:                                     # chưa biết đi từ đâu -> cho luôn giá từ đầu kia
        other = _BY_ID["ho_chi_minh" if res["origin"] != "ho_chi_minh" else "ha_noi"]
        if other["id"] != route[0][0]["id"]:
            alt = pricing.estimate(route, people, other, month, tickets_of, res["style"])
            res["alt_origin"] = {"origin": other["id"], "origin_name": other["name"], "total_vnd": alt["total_vnd"],
                                 "transport_round_trip_vnd": alt["transport_round_trip_vnd"],
                                 "label": alt["transport"]["label"]}
    if budget_vnd and not res["within_budget"] and len(route) == 1 and days > 1:
        for n in range(int(days) - 1, 0, -1):           # vượt ngay cả mức rẻ nhất -> rút ngắn còn mấy ngày thì vừa
            short = pricing.estimate([(dest, n)], people, org or default_origin(dest), month,
                                     lambda tier: build_trip([(dest, n)], False, pricing.TICKET_CAP[tier])[1],
                                     res["style"])
            if short["total_vnd"] <= budget_vnd:
                res["fit_days"] = {"days": n, "total_vnd": short["total_vnd"]}
                break
    return res


_daily = {}


def daily_cost(dest):
    """Chi phí tại chỗ / người / ngày theo từng mức (2 người, số ngày hợp lý, chưa gồm vé đường dài)."""
    if dest["id"] not in _daily:
        out = {}
        for tier in pricing.top_tiers([dest]):
            n = max(2, dest["days"][1])
            tk = build_trip([(dest, n)], False, pricing.TICKET_CAP[tier])[1][0]
            c = pricing.leg_cost(dest, n, n - 1, 2, tier, tk, None)
            out[tier] = int(round(sum(v[1] for v in c.values()) / 2 / n, -4))
        _daily[dest["id"]] = out
    return _daily[dest["id"]]


def cost_example(dest, month=None, origin=None):
    """Ví dụ chi phí 2 người, số ngày hợp lý: từ mức rẻ nhất tới mức cao nhất."""
    n = dest["days"][1]
    b = estimate_budget(dest, n, 2, None, None, month, origin)
    v = list(b["all_styles_vnd"].values())
    return {"days": n, "people": 2, "origin_name": b["origin_name"], "low_vnd": min(v), "high_vnd": max(v),
            "low_style": STYLE_VI[next(iter(b["all_styles_vnd"]))], "high_style": STYLE_VI[list(b["all_styles_vnd"])[-1]]}


SLOT_VI = {"morning": "sáng", "afternoon": "chiều", "evening": "tối", "fullday": "cả ngày"}


def km(a, b):
    """Khoảng cách đường chim bay (km) giữa 2 điểm có lat/lon; thiếu tọa độ -> 0."""
    if "lat" not in a or "lat" not in b:
        return 0.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dl = math.radians(b["lon"] - a["lon"])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _day_frames(days, first=True, last=True):
    full = ["morning", "afternoon", "evening"]
    if days == 1:
        return [full if first else ["afternoon"] if last else ["afternoon", "evening"]]
    frames = [["afternoon", "evening"]]                      # ngày đến: nhận phòng / di chuyển buổi sáng
    frames += [list(full) for _ in range(days - 2)]
    frames.append(["morning"] if last else list(full))       # ngày về (chặng giữa thì còn trọn ngày)
    return frames


def build_itinerary(dest, days, rainy=False, first=True, last=True, cap=None):
    """Lập lịch trình theo không gian như một hướng dẫn viên:
      * mỗi ngày tập trung một khu (zone) -> không chạy xuyên thành phố giữa sáng và chiều
      * điểm "cả ngày" (du thuyền, Bà Nà, VinWonders...) chiếm trọn một ngày giữa chuyến
      * buổi tối dành cho điểm về đêm (chợ đêm, show, phố đi bộ) gần khu của ngày đó
      * mưa -> ưu tiên điểm trong nhà; hết điểm thì để thời gian tự do, không lặp lại điểm cũ
    """
    included = {}                       # điểm nằm trong tour khác (vd. hang Sửng Sốt trong du thuyền)
    for a in dest["attractions"]:
        if a.get("part_of"):
            included.setdefault(a["part_of"], []).append(a["name"])
    pool = [a for a in dest["attractions"] if not a.get("part_of")]
    if cap:                                                  # bỏ điểm vé quá đắt so với mức chi (điểm chính: nới gấp 4)
        pool = [a for i, a in enumerate(pool) if a.get("ticket_vnd", 0) <= cap * (4 if i == 0 else 1)]
    rank = {a["name"]: i for i, a in enumerate(pool)}
    trips = list(dest.get("day_trips") or [])
    if rainy:
        pool.sort(key=lambda a: (not a.get("indoor"), rank[a["name"]]))
    used = set()
    foods = dest["foods"]
    frames = _day_frames(days, first, last)

    def take(cands, anchor, want_slot):
        cands = [a for a in cands if a["name"] not in used]
        if not cands:
            return None
        def score(a):
            same_zone = anchor is not None and a.get("zone") == anchor.get("zone")
            dist = km(anchor, a) if anchor is not None else 0
            slot_ok = a.get("slot") == want_slot
            return (not same_zone, round(dist / 5), not slot_ok,
                    (not a.get("indoor")) if rainy else 0, rank[a["name"]])
        best = min(cands, key=score)
        used.add(best["name"])
        return best

    plan = []
    for d, frame in enumerate(frames, start=1):
        sched, anchor = [], None
        middle = 1 < d < len(frames) or (len(frames) == 1 and first) or (1 < d == len(frames) and not last)
        fullday = [a for a in pool if a.get("slot") == "fullday" and a["name"] not in used]
        # Điểm cả ngày ít nổi bật (thường ở xa): chỉ xếp khi các điểm gần đã gần hết
        near_left = sum(1 for a in pool if a.get("slot") in ("morning", "afternoon") and a["name"] not in used)
        if near_left >= 3:
            fullday = [a for a in fullday if rank[a["name"]] <= 2]
        # Chuyến 2 ngày không có "ngày giữa": nếu điểm cả ngày là điểm chủ lực (top 2, vd. du thuyền Hạ Long)
        # thì dành ngày 2 cho nó rồi chiều tối về, thay vì bỏ lỡ.
        signature_last = last and days == 2 and d == 2 and bool(fullday) and rank[fullday[0]["name"]] <= 1
        if (middle or signature_last) and fullday and not rainy:
            a = fullday[0]
            used.add(a["name"])
            sched.append({"slot": "fullday", "name": a["name"], "area": a.get("area"),
                          "includes": included.get(a["name"], [])})
            anchor = a
            frame = [s for s in frame if s == "evening"]
        for slot in frame:
            if slot == "evening":
                a = take([x for x in pool if x.get("slot") == "evening"], anchor, "evening")
            else:
                a = take([x for x in pool if x.get("slot") != "fullday"
                          and (x.get("slot") != "evening" or anchor is None)], anchor, slot)
            if a is None:
                continue
            if anchor is None:
                anchor = a
            sched.append({"slot": slot, "name": a["name"], "area": a.get("area")})
        item = {"day": d, "activities": [x["name"] for x in sched], "schedule": sched,
                "area": anchor.get("area") if anchor else None,
                "food": foods[(d - 1) % len(foods)]}
        if not sched and middle and trips:
            item["note"] = "Đi tour trong ngày: " + trips.pop(0)
        elif not sched and middle:
            item["note"] = "Ngày tự do: nghỉ ngơi, khám phá quán xá quanh nơi ở"
        if d == 1 and days > 1 and first:
            item["note"] = "Đến nơi, nhận phòng"
        if d == len(frames) and days > 1 and last:
            item["note"] = ("Trả phòng sớm, đi cả ngày rồi chiều tối về" if sched and sched[0]["slot"] == "fullday"
                            else "Mua đặc sản, trả phòng, về")
        plan.append(item)
    return plan


def itinerary_max_jump_km(plan, dests):
    """Chỉ số chất lượng: quãng di chuyển lớn nhất giữa 2 hoạt động liên tiếp trong cùng ngày."""
    dests = dests if isinstance(dests, list) else [dests]
    by_name = {a["name"]: a for d in dests for a in d["attractions"] if not a.get("part_of")}
    worst = 0.0
    for day in plan:
        acts = [by_name[n] for n in day["activities"] if n in by_name]
        for a, b in zip(acts, acts[1:]):
            worst = max(worst, km(a, b))
    return round(worst, 1)


def travel_context(dest, month=None):
    """Bối cảnh kiểu hướng dẫn viên: vibe, lễ hội/độ đông theo tháng, cách di chuyển."""
    ctx = {"vibe": dest.get("vibe"), "getting_around": dest.get("getting_around")}
    if month:
        ev = (dest.get("events") or {}).get(str(month))
        if ev:
            ctx["event"] = ev
        ctx["crowded"] = month in (dest.get("crowd_months") or [])
    if dest.get("monthly_event"):
        ctx["monthly_event"] = dest["monthly_event"]
    return {k: v for k, v in ctx.items() if v not in (None, "")}


def in_region(dest, region):
    return region in (dest.get("subregion"), dest.get("region")) or {
        "Bắc": dest.get("subregion") in ("Tây Bắc", "Đông Bắc", "Đồng bằng sông Hồng"),
        "Trung": dest.get("subregion") in ("Bắc Trung Bộ", "Nam Trung Bộ"),
        "Nam": dest.get("subregion") in ("Đông Nam Bộ", "Miền Tây")}.get(region, False)


_TAG_PLACES = {"biển": r"\b(bien|bai|vinh|hon|dao|cu lao|mui|ghenh|ganh)\b", "đảo": r"\b(dao|hon|cu lao|bai)\b",
               "núi": r"\b(nui|dinh|deo|doi|thac|ban)\b", "thác": r"\bthac\b", "văn hóa": r"\b(chua|den|lang|pho co|bao tang|dinh)\b"}


def _highlights(dest, tags, n=2):
    """Hai điểm nổi bật, ưu tiên điểm đúng sở thích được hỏi (hỏi biển thì nêu bãi biển trước)."""
    pats = [_TAG_PLACES[t] for t in tags or [] if t in _TAG_PLACES]
    names = [a["name"] for a in dest["attractions"]]
    return sorted(names, key=lambda x: not any(re.search(p, norm(x)) for p in pats))[:n] if pats else names[:n]


def recommend(month=None, budget_vnd=None, days=None, people=None, origin=None, tags=None, region=None,
              climate=None, style=None, limit=5):
    """Gợi ý điểm đến trong cả 34 tỉnh thành theo mùa, ngân sách, số ngày, nơi xuất phát, sở thích.
    Trả các nơi khác tỉnh, khác vùng, kèm số ngày hợp lý và khoảng chi phí / người."""
    org = get_destination(origin) if origin else _BY_ID.get(config.DEFAULT_ORIGIN) or _BY_ID["ha_noi"]
    group = max(1, int(people or 1))
    budget_pp = budget_vnd / group if budget_vnd else None
    party = people or 2                                  # giá / người tính cho phòng đôi nếu chưa rõ số người
    tags = tags or []
    scored = []
    for d in DESTINATIONS:
        if d["id"] == org["id"] or (region and not in_region(d, region)):
            continue
        lo, ideal, hi = d["days"]
        n = min(days, MAX_DAYS) if days else ideal
        score = 0.45 * FAME.get(d["id"], 1)
        if month:
            score += 3 if month in d["best_months"] else (-3 if month in d["rainy_months"] else 0)
        match = [t for t in tags if t in d.get("tags", [])]
        if any(t in ("biển", "đảo") for t in tags) and not any(t in ("biển", "đảo") for t in match):
            continue                                     # hỏi đi biển thì không đưa nơi không có biển
        score += 3 * len(match) - (5 if tags and not match else 0)
        temp = temp_of(d, month)
        cold_sea = "biển" in match and temp is not None and temp < 21
        if cold_sea:
            score -= 1.5
        if climate and temp is not None:
            score += max(-5, min(3, (temp - 22) if climate == "warm" else (22 - temp)))
        if days:
            score -= 3 * max(0, lo - days) + 0.4 * max(0, days - hi)
        pre = pricing.transport_options(org, d, party)
        hours = pricing.choose_transport(pre, pricing.season_of(d, month), style or "mid", n)["hours"]
        limit_h = {1: 2.5, 2: 4.0}.get(n, 2.0 * n)        # đi đường quá lâu so với độ dài chuyến thì trừ điểm
        score -= max(0.0, hours - limit_h) * (3.0 if n == 1 else 1.2)
        scored.append([score, d, n])
    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    # Tính giá chi tiết cho nhóm dẫn đầu; có ngân sách thì xét rộng hơn
    cand = []
    for score, d, n in scored[:45 if budget_vnd else 18]:
        b = estimate_budget(d, n, party, None, None, month, org["id"])
        per = {k: v / party for k, v in b["all_styles_vnd"].items()}
        fit = [k for k, v in per.items() if not budget_pp or v <= budget_pp]
        score -= 0.15 * per.get("mid", min(per.values())) / 1e6           # ngang nhau thì ưu tiên nơi rẻ hơn
        if budget_pp:
            score += 0.3 * len(fit) if fit else -6 - 2 * (min(per.values()) / budget_pp - 1)
        want = style if style in per else (fit[-1] if budget_pp and fit else "mid" if "mid" in per else list(per)[-1])
        cand.append([score, d, n, b, per, want])
    out, provs, subs = [], set(), {}
    while cand and len(out) < limit:
        best = max(cand, key=lambda c: c[0] - (4 if c[1]["province"] in provs else 0)
                   - (0 if region else 0.9 * subs.get(c[1].get("subregion"), 0)))
        cand.remove(best)
        score, d, n, b, per, want = best
        provs.add(d["province"])
        subs[d.get("subregion")] = subs.get(d.get("subregion"), 0) + 1
        lowest = min(per.values())
        out.append({"name": d["name"], "id": d["id"], "province": (province_of(d) or {}).get("name"),
                    "days": n, "suggested_days": d["days"], "origin_name": b["origin_name"],
                    "min_cost_vnd": int(round(lowest, -4)), "cost_vnd": int(round(per[want], -4)),
                    "style": want, "style_vi": STYLE_VI[want], "costs_vnd": {k: int(round(v, -4)) for k, v in per.items()},
                    "over_budget": bool(budget_pp and lowest > budget_pp),
                    "transport": b["transport"]["label"], "transport_hours": b["transport"]["hours"],
                    "highlights": _highlights(d, tags), "tags": d.get("tags", [])[:4],
                    "vibe": d.get("vibe"), "event": (d.get("events") or {}).get(str(month)) if month else None,
                    "reason": (month_assessment(d, month) if month else d["climate"]) + (
                        " Trời lạnh, hợp ngắm cảnh và ăn hải sản hơn là tắm biển."
                        if "biển" in tags and (temp_of(d, month) or 30) < 21 else "")})
    return out


def all_provinces(month=None, origin=None):
    """Mỗi tỉnh thành một gợi ý chính (34 dòng): điểm đến, số ngày, chi phí / người từ rẻ nhất tới cao nhất."""
    rows = []
    for p in PROVINCES:
        ds = [_BY_ID[i] for i in p["destinations"]]
        d = max(ds, key=lambda x: (FAME.get(x["id"], 1) + (1 if month in x["best_months"] else 0), x is ds[0]))
        b = estimate_budget(d, d["days"][1], 2, None, None, month, origin)
        v = [x / 2 for x in b["all_styles_vnd"].values()]
        rows.append({"province": p["name"], "merged_from": p["merged_from"], "destination": d["name"], "id": d["id"],
                     "days": d["days"], "low_vnd": int(round(min(v), -4)), "high_vnd": int(round(max(v), -4)),
                     "good_now": month in d["best_months"], "origin_name": b["origin_name"],
                     "others": [x["name"] for x in ds if x is not d]})
    return rows


for _d in DESTINATIONS:                                 # trường cũ, giữ cho code / dataset đang dùng
    _d["daily_cost_vnd"] = daily_cost(_d)
    _d["transport_vnd"] = int(round(pricing.typical_fare(pricing.choose_transport(
        pricing.transport_options(default_origin(_d), _d, 2), "normal", "mid"), "normal", "mid"), -4))
