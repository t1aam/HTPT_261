"""Dựng dữ liệu 34 tỉnh thành từ các file soạn tay trong data_build/ -> data/*.json.

    python data_build/build_places.py            # dùng cache nếu có, chỉ gọi mạng phần còn thiếu
    python data_build/build_places.py --offline  # không gọi mạng (chỉ dùng cache)

Nguồn:
  * Soạn tay : places_bac.txt, places_trung_nam.txt (điểm mới), old_extra.json (bổ sung 10 điểm cũ).
  * Nominatim/OpenStreetMap (ODbL)      : kiểm tra tọa độ từng điểm tham quan (1 request/giây, có cache).
  * OSRM (dữ liệu OpenStreetMap)        : ma trận quãng đường / thời gian đường bộ giữa mọi điểm đến.
  * NASA POWER climatology 2001-2025    : nhiệt độ trung bình từng tháng (hiệu chỉnh theo độ cao).
Đầu ra:
  data/destinations_vn.json   các điểm đến mới (đủ trường như destinations.json + geo)
  data/destinations_old.json  trường bổ sung cho 10 điểm cũ
  data/provinces.json         34 tỉnh thành, tên cũ trước sáp nhập, danh sách điểm đến
  data/transport.json         ma trận km / giờ đường bộ
  data/climate.json           nhiệt độ trung bình từng tháng
  data_build/report.txt       các điểm lệch tọa độ cần xem lại bằng tay
"""

import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), "data")
UA = "edu-data-check/1.0"
OFFLINE = "--offline" in sys.argv
SLOTS = {"m": "morning", "a": "afternoon", "e": "evening", "f": "fullday"}

# 34 tỉnh thành từ 1/7/2025 (Nghị quyết 202/2025/QH15): (id, tên, tỉnh cũ được gộp vào, điểm đến chính)
PROVINCES = [
    ("ha_noi", "Hà Nội", [], "ha_noi"), ("hue", "Huế", ["Thừa Thiên Huế"], "hue"),
    ("hai_phong", "Hải Phòng", ["Hải Dương"], "hai_phong"), ("da_nang", "Đà Nẵng", ["Quảng Nam"], "da_nang"),
    ("ho_chi_minh", "TP. Hồ Chí Minh", ["Bình Dương", "Bà Rịa - Vũng Tàu"], "ho_chi_minh"),
    ("can_tho", "Cần Thơ", ["Sóc Trăng", "Hậu Giang"], "can_tho"),
    ("lai_chau", "Lai Châu", [], "lai_chau"), ("dien_bien", "Điện Biên", [], "dien_bien"),
    ("son_la", "Sơn La", [], "moc_chau"), ("lang_son", "Lạng Sơn", [], "lang_son"),
    ("quang_ninh", "Quảng Ninh", [], "ha_long"), ("thanh_hoa", "Thanh Hóa", [], "sam_son"),
    ("nghe_an", "Nghệ An", [], "vinh_cua_lo"), ("ha_tinh", "Hà Tĩnh", [], "ha_tinh"),
    ("cao_bang", "Cao Bằng", [], "cao_bang"), ("tuyen_quang", "Tuyên Quang", ["Hà Giang"], "tuyen_quang"),
    ("lao_cai", "Lào Cai", ["Yên Bái"], "sa_pa"), ("thai_nguyen", "Thái Nguyên", ["Bắc Kạn"], "thai_nguyen"),
    ("phu_tho", "Phú Thọ", ["Vĩnh Phúc", "Hòa Bình"], "phu_tho"),
    ("bac_ninh", "Bắc Ninh", ["Bắc Giang"], "bac_ninh"), ("hung_yen", "Hưng Yên", ["Thái Bình"], "hung_yen"),
    ("ninh_binh", "Ninh Bình", ["Hà Nam", "Nam Định"], "ninh_binh"),
    ("quang_tri", "Quảng Trị", ["Quảng Bình"], "quang_tri"),
    ("quang_ngai", "Quảng Ngãi", ["Kon Tum"], "ly_son"), ("gia_lai", "Gia Lai", ["Bình Định"], "pleiku"),
    ("khanh_hoa", "Khánh Hòa", ["Ninh Thuận"], "nha_trang"),
    ("lam_dong", "Lâm Đồng", ["Đắk Nông", "Bình Thuận"], "da_lat"),
    ("dak_lak", "Đắk Lắk", ["Phú Yên"], "buon_ma_thuot"), ("dong_nai", "Đồng Nai", ["Bình Phước"], "dong_nai"),
    ("tay_ninh", "Tây Ninh", ["Long An"], "tay_ninh"),
    ("vinh_long", "Vĩnh Long", ["Bến Tre", "Trà Vinh"], "vinh_long"),
    ("dong_thap", "Đồng Tháp", ["Tiền Giang"], "sa_dec"), ("ca_mau", "Cà Mau", ["Bạc Liêu"], "ca_mau"),
    ("an_giang", "An Giang", ["Kiên Giang"], "chau_doc"),
]
BIG = {"Đồng bằng sông Hồng": "Bắc", "Đông Bắc": "Bắc", "Tây Bắc": "Bắc", "Bắc Trung Bộ": "Trung",
       "Nam Trung Bộ": "Trung", "Tây Nguyên": "Tây Nguyên", "Đông Nam Bộ": "Nam", "Miền Tây": "Nam"}

# Vé tham quan 10 điểm cũ (nghìn đồng, người lớn Việt Nam). Đà Nẵng, Hội An, Huế: bảng giá 2026 đã tra;
# còn lại là mức tham khảo.
OLD_TICKETS = {
    "da_nang": {"Bà Nà Hills & Cầu Vàng": 1000, "Ngũ Hành Sơn": 40, "Bảo tàng Điêu khắc Chăm": 60},
    "hoi_an": {"Phố cổ & Chùa Cầu": 80, "Thả đèn hoa đăng sông Hoài": 50, "Rừng dừa Bảy Mẫu": 150,
               "Show Ký ức Hội An": 600, "Lớp học nấu ăn làng rau Trà Quế": 600},
    "hue": {"Đại Nội - Hoàng thành Huế": 200, "Lăng Khải Định": 150, "Lăng Tự Đức": 150,
            "Bảo tàng Cổ vật Cung đình": 50, "Nghe ca Huế trên sông Hương": 150},
    "sa_pa": {"Đỉnh Fansipan (cáp treo)": 850, "Bản Cát Cát": 150,
              "Thung lũng Mường Hoa - Lao Chải - Tả Van": 80, "Đèo Ô Quy Hồ & Thác Bạc": 70,
              "Tắm lá thuốc người Dao đỏ": 200},
    "ha_long": {"Du thuyền vịnh Hạ Long": 800, "Bảo tàng Quảng Ninh": 40, "Sun World Hạ Long": 350},
    "da_lat": {"Thung lũng Tình Yêu": 250, "Thác Datanla (máng trượt)": 250, "Ga Đà Lạt": 50,
               "Crazy House (Biệt thự Hằng Nga)": 80, "Quán cà phê view đồi thông": 80},
    "nha_trang": {"Tour 4 đảo vịnh Nha Trang": 400, "Tháp Bà Ponagar": 30, "VinWonders Nha Trang": 850,
                  "Tắm bùn khoáng I-Resort": 350, "Viện Hải dương học": 40},
    "phu_quoc": {"Cáp treo Hòn Thơm": 750, "Grand World & show Tinh hoa Việt Nam": 300, "Vinpearl Safari": 650},
    "ho_chi_minh": {"Dinh Độc Lập": 65, "Bảo tàng Chứng tích Chiến tranh": 40, "Địa đạo Củ Chi": 70,
                    "Du thuyền sông Sài Gòn buổi tối": 450},
}


def norm(text):
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text.lower()).strip()


def km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def ints(s):
    return [int(x) for x in s.split(",") if x.strip()]


def parse_txt(path):
    out, d = [], None
    for ln, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.rstrip("\n")
        if not line.strip():
            continue
        try:
            if line.startswith("@"):
                did, name, prov, sub, days, idx, top = line[1:].split("|")
                d = {"id": did, "name": name, "province": prov, "subregion": sub, "region": BIG[sub],
                     "days": ints(days), "index": [float(x) for x in idx.split(",")], "top": top, "attractions": []}
                out.append(d)
            elif line.startswith("- "):
                nm, zone, area, ll, slot, hours, io, ticket, vibe = line[2:].split("|")
                lat, lon = (float(x) for x in ll.split(","))
                d["attractions"].append({
                    "name": nm, "indoor": io == "i", "zone": zone, "area": area, "lat": lat, "lon": lon,
                    "slot": SLOTS[slot], "hours": float(hours), "vibe": [v.strip() for v in vibe.split(",")],
                    "ticket_vnd": int(ticket) * 1000})
            else:
                key, val = line.split(":", 1)
                val = val.strip()
                if key == "n":
                    d["names"] = [x.strip() for x in val.split(";")]
                elif key in "brc":
                    d[{"b": "best_months", "r": "rainy_months", "c": "crowd_months"}[key]] = ints(val)
                elif key == "t":
                    d["tags"] = [x.strip() for x in val.split(";")]
                elif key == "f":
                    d["foods"] = [x.strip() for x in val.split(";")]
                elif key == "e":
                    d["events"] = {k.strip(): v.strip() for k, v in
                                   (x.split("=", 1) for x in re.split(r";\s*(?=\d+=)", val))}
                elif key == "d":
                    d["day_trips"] = [x.strip() for x in val.split(";")]
                elif key == "x":
                    ll, price, desc = val.split("|")
                    (lat, lon), (lo, hi) = (map(float, ll.split(",")), map(int, price.split(",")))
                    d["port"] = {"lat": lat, "lon": lon, "low": lo, "high": hi, "desc": desc}
                else:
                    d[{"k": "climate", "p": "tips", "v": "vibe", "g": "getting_around"}[key]] = val
        except (ValueError, KeyError) as err:
            sys.exit("%s:%d lỗi định dạng (%r): %s" % (os.path.basename(path), ln, err, line[:120]))
    return out


# ------------------------------------------------------------------ mạng + cache
def cache(name):
    p = os.path.join(HERE, "cache_%s.json" % name)
    return p, (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {})


def save(path, obj, indent=None):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)


def get_json(url, timeout=60, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}),
                                        timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as err:
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))


def queries(name):
    """Các cách gọi tên để tra bản đồ: bỏ ngoặc, tách phần ghép '&', ' - '."""
    inside = re.findall(r"\(([^)]*)\)", name)
    base = re.sub(r"\s*\([^)]*\)", "", name).strip()
    parts = [base] + [p.strip() for p in re.split(r"\s&\s|\s-\s|\svà\s|,", base)] + [i.split(",")[0] for i in inside]
    drop = re.compile(r"^(đi thuyền|tour|đạp xe|phố đi bộ|chợ đêm|săn mây|ngắm|xem|nghe|múa|cà phê|hải sản|phố ẩm thực|"
                      r"food tour|lửa trại|trung tâm .* buổi tối|phố đêm)", re.I)
    seen = []
    for p in parts:
        if len(p) >= 5 and not drop.search(p) and p not in seen:
            seen.append(p)
    return seen[:3]


def geocode(dests):
    path, c = cache("geo")
    todo = [(d, a) for d in dests for a in d["attractions"] if "%s|%s" % (d["id"], a["name"]) not in c]
    if OFFLINE or "--no-geocode" in sys.argv:
        todo = []
    for n, (d, a) in enumerate(todo, 1):
        hit = None
        for q in queries(a["name"]):
            for bounded in (True, False):
                p = {"q": q, "format": "json", "limit": 3, "countrycodes": "vn", "accept-language": "vi"}
                if bounded:
                    p.update(viewbox="%f,%f,%f,%f" % (a["lon"] - .35, a["lat"] + .35, a["lon"] + .35, a["lat"] - .35),
                             bounded=1)
                try:
                    res = get_json("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(p), 30)
                except Exception as err:
                    print("  lỗi", q, err, flush=True)
                    res = []
                time.sleep(1.1)
                if res:
                    best = min(res, key=lambda r: km((a["lat"], a["lon"]), (float(r["lat"]), float(r["lon"]))))
                    hit = {"lat": round(float(best["lat"]), 4), "lon": round(float(best["lon"]), 4), "q": q,
                           "name": best.get("display_name", "")[:120], "bounded": bounded,
                           "off_km": round(km((a["lat"], a["lon"]), (float(best["lat"]), float(best["lon"]))), 1)}
                    break
            if hit and hit["bounded"]:
                break
        c["%s|%s" % (d["id"], a["name"])] = hit
        if n % 20 == 0 or n == len(todo):
            save(path, c, 0)
            print("geocode %d/%d" % (n, len(todo)), flush=True)
    if todo:
        save(path, c, 0)
    return c


def center(d):
    """Điểm đại diện = điểm tham quan trong zone đông nhất (tránh kéo lệch bởi điểm cách 100 km)."""
    zones = {}
    for a in d["attractions"]:
        if a.get("lat"):
            zones.setdefault(a.get("zone"), []).append((a["lat"], a["lon"]))
    pts = max(zones.values(), key=len)
    return round(sum(p[0] for p in pts) / len(pts), 4), round(sum(p[1] for p in pts) / len(pts), 4)


def road_matrix(dests):
    path, c = cache("osrm")
    pts = {d["id"]: ((d["port"]["lat"], d["port"]["lon"]) if d.get("port") else d["center"]) for d in dests}
    ids = [d["id"] for d in dests]
    sig = ";".join("%.3f,%.3f" % (pts[i][1], pts[i][0]) for i in ids)
    if c.get("sig") != sig and not OFFLINE:
        r = get_json("https://router.project-osrm.org/table/v1/driving/%s?annotations=distance,duration" % sig, 120)
        c = {"sig": sig, "ids": ids, "km": [[round((x or 0) / 1000) for x in row] for row in r["distances"]],
             "hours": [[round((x or 0) / 3600, 1) for x in row] for row in r["durations"]]}
        save(path, c)
    return {k: c[k] for k in ("ids", "km", "hours")}


def climate(dests):
    path, c = cache("nasa")
    need = [d for d in dests if d["id"] not in c]
    if need and not OFFLINE:
        elev = get_json("https://api.open-meteo.com/v1/elevation?latitude=%s&longitude=%s" % (
            ",".join(str(d["center"][0]) for d in need), ",".join(str(d["center"][1]) for d in need)))["elevation"]
        for d, el in zip(need, elev):
            r = get_json("https://power.larc.nasa.gov/api/temporal/climatology/point?parameters=T2M,PRECTOTCORR"
                         "&community=RE&longitude=%s&latitude=%s&format=JSON" % (d["center"][1], d["center"][0]))
            grid = r["geometry"]["coordinates"][2]
            par = r["properties"]["parameter"]
            mon = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
            c[d["id"]] = {"elev": el, "grid_elev": grid, "t": [par["T2M"][m] for m in mon],
                          "rain_mm": [round(par["PRECTOTCORR"][m] * 30.4) for m in mon]}
            print("nasa", d["id"], flush=True)
            save(path, c, 0)
            time.sleep(0.5)
    return c


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    new = parse_txt(os.path.join(HERE, "places_bac.txt")) + parse_txt(os.path.join(HERE, "places_trung_nam.txt"))
    old = json.load(open(os.path.join(DATA, "destinations.json"), encoding="utf-8"))["destinations"]
    geo = json.load(open(os.path.join(DATA, "destinations_geo.json"), encoding="utf-8"))["destinations"]
    extra = {k: v for k, v in json.load(open(os.path.join(HERE, "old_extra.json"), encoding="utf-8")).items()
             if k[0] != "_"}
    fix = os.path.join(HERE, "coord_fix.json")         # sửa tay sau khi xem report.txt
    fixes = json.load(open(fix, encoding="utf-8")) if os.path.exists(fix) else {}

    report, stat = [], {"osm": 0, "approx": 0, "fixed": 0}
    more = parse_txt(os.path.join(HERE, "places_old_more.txt"))      # thêm điểm tham quan, món ăn cho 10 điểm cũ
    g = geocode(new + more)
    for d in new + more:
        for a in d["attractions"]:
            key = "%s|%s" % (d["id"], a["name"])
            hit = g.get(key)
            if key in fixes:
                a["lat"], a["lon"] = fixes[key]
                a["geo_src"] = "fixed"
            elif hit and hit["off_km"] <= 8:
                a["lat"], a["lon"], a["geo_src"] = hit["lat"], hit["lon"], "osm"
            else:
                a["geo_src"] = "approx"
                if hit:
                    report.append("%6.1f km  %-60s mine=%.3f,%.3f osm=%.3f,%.3f  [%s] %s" % (
                        hit["off_km"], key, a["lat"], a["lon"], hit["lat"], hit["lon"], hit["q"], hit["name"][:90]))
            stat[a["geo_src"]] += 1
        if d in more:
            extra[d["id"]].update(more=d["attractions"], more_foods=d["foods"])
            if d.get("day_trips"):
                extra[d["id"]]["day_trips"] = d["day_trips"]
            continue
        d["center"] = center(d)
        d["aliases"] = list(dict.fromkeys(norm(x.rstrip("!~")) for x in d["names"] if x[-1] != "!"))
    for d in old:
        ats = [dict(a, **geo.get(d["id"], {}).get("attractions", {}).get(a["name"], {})) for a in d["attractions"]]
        e = extra[d["id"]]
        e["center"] = center({"attractions": ats})
        e["tickets"] = {k: v * 1000 for k, v in {**e["tickets"], **OLD_TICKETS.get(d["id"], {})}.items()}
        unknown = set(e["tickets"]) - {a["name"] for a in d["attractions"]}
        assert not unknown, unknown

    alld = [{"id": k, "center": v["center"], "port": v.get("port")} for k, v in extra.items()] + new
    ids = [d["id"] for d in alld]
    assert len(ids) == len(set(ids))
    provs = []
    prov_of = {**{k: v["province"] for k, v in extra.items()}, **{d["id"]: d["province"] for d in new}}
    for pid, name, merged, main_dest in PROVINCES:
        mem = [i for i in ids if prov_of[i] == pid]
        assert main_dest in mem, (pid, main_dest, mem)
        provs.append({"id": pid, "name": name, "merged_from": merged, "main": main_dest,
                      "destinations": [main_dest] + [m for m in mem if m != main_dest]})
    assert len(provs) == 34 and set(prov_of.values()) == {p["id"] for p in provs}

    roads = road_matrix(alld)
    clim = climate(alld)
    temps = {k: [round(t - 0.006 * (v["elev"] - v["grid_elev"])) for t in v["t"]] for k, v in clim.items()}
    for d in new:                                      # đối chiếu tháng soạn tay với mưa NASA
        rain = clim.get(d["id"], {}).get("rain_mm")
        if rain:
            for m in d["best_months"]:
                if rain[m - 1] > 330:
                    report.append("MƯA   %s tháng %d là 'tháng đẹp' nhưng NASA %d mm" % (d["id"], m, rain[m - 1]))
            assert not set(d["best_months"]) & set(d["rainy_months"]), d["id"]
    meta = {"version": 1, "built": time.strftime("%Y-%m-%d"),
            "note": "Soan tay tu kien thuc pho bien; toa do doi chieu OpenStreetMap (geo_src=osm), phan con lai xap xi. "
                    "Gia ve tham quan la muc tham khao 2026, can kiem tra truoc khi di."}
    save(os.path.join(DATA, "destinations_vn.json"), {"_meta": meta, "destinations": new}, 1)
    save(os.path.join(DATA, "destinations_old.json"), {"_meta": meta, "destinations": extra}, 1)
    save(os.path.join(DATA, "provinces.json"), {"_meta": {"source": "Nghi quyet 202/2025/QH15, hieu luc 1/7/2025"},
                                               "provinces": provs}, 1)
    save(os.path.join(DATA, "transport.json"), {"_meta": {"source": "OSRM / OpenStreetMap (ODbL)",
                                                          "built": meta["built"]}, **roads})
    save(os.path.join(DATA, "climate.json"), {"_meta": {"source": "NASA POWER 2001-2025, hieu chinh 6 do C/km"},
                                             "temp_c": temps})
    with open(os.path.join(HERE, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(report, reverse=True)))
    print("điểm đến:", len(ids), "| tỉnh:", len(provs), "| điểm tham quan mới:", sum(stat.values()), stat,
          "| cần xem:", len(report))


if __name__ == "__main__":
    main()
