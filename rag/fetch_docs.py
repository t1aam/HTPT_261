"""Tải tài liệu nguồn mở cho RAG: bài Wikivoyage (vi + en) và Wikipedia tiếng Việt của từng điểm đến.

    python rag/fetch_docs.py            # tải vào rag_docs/<nguon>/<id>.md + rag_docs/manifest.json

Giấy phép: nội dung Wikivoyage / Wikipedia theo CC BY-SA 4.0 -> được dùng lại, phải ghi nguồn
(mỗi file có tiêu đề, URL, revision, ngày tải) và chia sẻ lại cùng giấy phép.
Chỉ dùng thư viện chuẩn. Không gửi thông tin cá nhân nào trong request (User-Agent chung chung).
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "rag_docs")
UA = "rag-doc-fetcher/1.0 (educational use)"

# id trong knowledge base -> tên bài ở từng nguồn. in_kb=False: chưa có dữ liệu chi phí/lịch trình, chỉ dùng cho RAG.
DESTINATIONS = [
    ("ha_noi", True, {"vi.wikivoyage": "Hà Nội", "en.wikivoyage": "Hanoi", "vi.wikipedia": "Hà Nội"}),
    ("ha_long", True, {"vi.wikivoyage": "Vịnh Hạ Long", "en.wikivoyage": "Ha Long Bay", "vi.wikipedia": "Vịnh Hạ Long"}),
    ("sa_pa", True, {"vi.wikivoyage": "Sa Pa", "en.wikivoyage": "Sapa", "vi.wikipedia": "Sa Pa"}),
    ("hue", True, {"vi.wikivoyage": "Huế", "en.wikivoyage": "Hue", "vi.wikipedia": "Huế"}),
    ("da_nang", True, {"vi.wikivoyage": "Đà Nẵng", "en.wikivoyage": "Da Nang", "vi.wikipedia": "Đà Nẵng"}),
    ("hoi_an", True, {"vi.wikivoyage": "Hội An", "en.wikivoyage": "Hoi An", "vi.wikipedia": "Hội An"}),
    ("nha_trang", True, {"vi.wikivoyage": "Nha Trang", "en.wikivoyage": "Nha Trang", "vi.wikipedia": "Nha Trang"}),
    ("da_lat", True, {"vi.wikivoyage": "Đà Lạt", "en.wikivoyage": "Da Lat", "vi.wikipedia": "Đà Lạt"}),
    ("ho_chi_minh", True, {"vi.wikivoyage": "Thành phố Hồ Chí Minh", "en.wikivoyage": "Ho Chi Minh City",
                           "vi.wikipedia": "Thành phố Hồ Chí Minh"}),
    ("phu_quoc", True, {"vi.wikivoyage": "Phú Quốc", "en.wikivoyage": "Phu Quoc", "vi.wikipedia": "Phú Quốc"}),
    ("ninh_binh", True, {"vi.wikivoyage": "Ninh Bình", "en.wikivoyage": "Ninh Binh", "vi.wikipedia": "Ninh Bình"}),
    ("ha_giang", True, {"vi.wikivoyage": "Hà Giang", "en.wikivoyage": "Ha Giang", "vi.wikipedia": "Hà Giang"}),
    ("quy_nhon", True, {"vi.wikivoyage": "Quy Nhơn", "en.wikivoyage": "Quy Nhon", "vi.wikipedia": "Quy Nhơn (thành phố)"}),
    ("phong_nha", True, {"vi.wikivoyage": "Phong Nha-Kẻ Bàng", "en.wikivoyage": "Phong Nha-Ke Bang National Park",
                          "vi.wikipedia": "Vườn quốc gia Phong Nha – Kẻ Bàng"}),
    ("can_tho", True, {"vi.wikivoyage": "Cần Thơ", "en.wikivoyage": "Can Tho", "vi.wikipedia": "Cần Thơ"}),
    ("mui_ne", True, {"vi.wikivoyage": "Mũi Né", "en.wikivoyage": "Mui Ne", "vi.wikipedia": "Mũi Né"}),
    # ----- Mở rộng đủ 34 tỉnh thành (15/12/2026). Giá trị có thể là danh sách nhiều bài.
    ("ba_vi", True, {"vi.wikipedia": ["Vườn quốc gia Ba Vì", "Làng cổ Đường Lâm"]}),
    ("hai_phong", True, {"vi.wikivoyage": "Hải Phòng", "en.wikivoyage": "Haiphong", "vi.wikipedia": ["Hải Phòng", "Đồ Sơn"]}),
    ("cat_ba", True, {"vi.wikivoyage": "Cát Bà", "en.wikivoyage": "Cat Ba", "vi.wikipedia": ["Quần đảo Cát Bà", "Vịnh Lan Hạ"]}),
    ("con_son", True, {"vi.wikipedia": ["Côn Sơn – Kiếp Bạc", "Đền Kiếp Bạc"]}),
    ("tuyen_quang", True, {"vi.wikivoyage": "Tuyên Quang", "en.wikivoyage": "Tuyen Quang", "vi.wikipedia": ["Hồ Na Hang", "Tân Trào"]}),
    ("cao_bang", True, {"vi.wikivoyage": "Cao Bằng", "en.wikivoyage": "Cao Bang", "vi.wikipedia": ["Thác Bản Giốc", "Động Ngườm Ngao", "Pác Bó"]}),
    ("lang_son", True, {"vi.wikivoyage": "Lạng Sơn", "en.wikivoyage": "Lang Son", "vi.wikipedia": ["Mẫu Sơn", "Lạng Sơn"]}),
    ("ba_be", True, {"vi.wikivoyage": "Ba Bể", "en.wikivoyage": "Ba Be National Park", "vi.wikipedia": ["Hồ Ba Bể", "Vườn quốc gia Ba Bể"]}),
    ("thai_nguyen", True, {"vi.wikivoyage": "Thái Nguyên", "en.wikivoyage": "Thai Nguyen", "vi.wikipedia": ["Hồ Núi Cốc", "Chè Thái Nguyên", "Bảo tàng Văn hóa các dân tộc Việt Nam"]}),
    ("bac_ninh", True, {"vi.wikivoyage": "Bắc Ninh", "en.wikivoyage": "Bac Ninh", "vi.wikipedia": ["Hội Lim", "Chùa Dâu", "Tranh Đông Hồ", "Chùa Bút Tháp"]}),
    ("hung_yen", True, {"vi.wikivoyage": "Hưng Yên", "en.wikivoyage": "Hung Yen", "vi.wikipedia": ["Phố Hiến", "Chùa Keo (Thái Bình)"]}),
    ("nam_dinh", True, {"vi.wikivoyage": "Nam Định", "en.wikivoyage": "Nam Dinh", "vi.wikipedia": ["Phủ Dầy", "Chùa Tam Chúc", "Đền Trần (Nam Định)"]}),
    ("yen_tu", True, {"en.wikivoyage": "Yen Tu", "vi.wikipedia": ["Yên Tử", "Uông Bí"]}),
    ("co_to", True, {"vi.wikivoyage": "Cô Tô", "en.wikivoyage": "Co To", "vi.wikipedia": ["Cô Tô"]}),
    ("binh_lieu", True, {"en.wikivoyage": "Mong Cai", "vi.wikipedia": ["Bình Liêu", "Trà Cổ"]}),
    ("lai_chau", True, {"vi.wikivoyage": "Lai Châu", "en.wikivoyage": "Lai Chau", "vi.wikipedia": ["Lai Châu", "Đèo Ô Quy Hồ", "Pu Ta Leng"]}),
    ("dien_bien", True, {"vi.wikivoyage": "Điện Biên Phủ", "en.wikivoyage": "Dien Bien Phu", "vi.wikipedia": ["Điện Biên Phủ", "Di tích chiến trường Điện Biên Phủ"]}),
    ("moc_chau", True, {"vi.wikivoyage": "Mộc Châu", "en.wikivoyage": "Moc Chau", "vi.wikipedia": ["Cao nguyên Mộc Châu", "Mộc Châu"]}),
    ("ta_xua", True, {"vi.wikipedia": ["Tà Xùa"]}),
    ("mu_cang_chai", True, {"vi.wikivoyage": "Mù Cang Chải", "en.wikivoyage": "Mu Cang Chai", "vi.wikipedia": ["Mù Cang Chải", "Đèo Khau Phạ"]}),
    ("bac_ha", True, {"vi.wikivoyage": "Bắc Hà", "en.wikivoyage": "Bac Ha", "vi.wikipedia": ["Chợ Bắc Hà", "Dinh Hoàng A Tưởng", "Y Tý"]}),
    ("phu_tho", True, {"vi.wikivoyage": "Phú Thọ", "en.wikivoyage": "Viet Tri", "vi.wikipedia": ["Đền Hùng", "Vườn quốc gia Xuân Sơn", "Hát xoan"]}),
    ("tam_dao", True, {"vi.wikivoyage": "Tam Đảo", "en.wikivoyage": "Tam Dao", "vi.wikipedia": ["Tam Đảo", "Vườn quốc gia Tam Đảo", "Khu di tích danh thắng Tây Thiên"]}),
    ("mai_chau", True, {"vi.wikivoyage": "Mai Châu", "en.wikivoyage": "Mai Chau", "vi.wikipedia": ["Mai Châu", "Hồ Hòa Bình"]}),
    ("sam_son", True, {"vi.wikivoyage": "Sầm Sơn", "en.wikivoyage": "Thanh Hoa", "vi.wikipedia": ["Sầm Sơn", "Thành nhà Hồ", "Lam Kinh"]}),
    ("pu_luong", True, {"en.wikivoyage": "Pu Luong Nature Reserve", "vi.wikipedia": ["Khu bảo tồn thiên nhiên Pù Luông"]}),
    ("vinh_cua_lo", True, {"vi.wikivoyage": "Vinh", "en.wikivoyage": "Vinh", "vi.wikipedia": ["Cửa Lò", "Khu di tích Kim Liên", "Vườn quốc gia Pù Mát"]}),
    ("ha_tinh", True, {"vi.wikivoyage": "Hà Tĩnh", "en.wikivoyage": "Ha Tinh", "vi.wikipedia": ["Chùa Hương Tích (Hà Tĩnh)", "Thiên Cầm", "Ngã ba Đồng Lộc"]}),
    ("quang_tri", True, {"vi.wikivoyage": "Quảng Trị", "en.wikivoyage": "Dong Ha", "vi.wikipedia": ["Thành cổ Quảng Trị", "Địa đạo Vịnh Mốc", "Cầu Hiền Lương"]}),
    ("ly_son", True, {"vi.wikivoyage": "Lý Sơn", "en.wikivoyage": "Ly Son", "vi.wikipedia": ["Lý Sơn"]}),
    ("mang_den", True, {"vi.wikivoyage": "Kon Tum", "en.wikivoyage": "Kon Tum", "vi.wikipedia": ["Măng Đen", "Nhà thờ chính tòa Kon Tum"]}),
    ("pleiku", True, {"vi.wikivoyage": "Pleiku", "en.wikivoyage": "Pleiku", "vi.wikipedia": ["Pleiku", "Biển Hồ (Gia Lai)", "Chư Đăng Ya"]}),
    ("tuy_hoa", True, {"vi.wikivoyage": "Tuy Hòa", "en.wikivoyage": "Tuy Hoa", "vi.wikipedia": ["Gành Đá Đĩa", "Tuy Hòa", "Mũi Đại Lãnh"]}),
    ("buon_ma_thuot", True, {"vi.wikivoyage": "Buôn Ma Thuột", "en.wikivoyage": "Buon Ma Thuot", "vi.wikipedia": ["Buôn Ma Thuột", "Hồ Lắk", "Buôn Đôn"]}),
    ("ninh_chu", True, {"vi.wikivoyage": "Phan Rang - Tháp Chàm", "en.wikivoyage": "Phan Rang", "vi.wikipedia": ["Vịnh Vĩnh Hy", "Tháp Po Klong Garai", "Vườn quốc gia Núi Chúa"]}),
    ("phu_quy", True, {"vi.wikipedia": ["Phú Quý"]}),
    ("ta_dung", True, {"vi.wikipedia": ["Vườn quốc gia Tà Đùng", "Gia Nghĩa", "Thác Dambri"]}),
    ("vung_tau", True, {"vi.wikivoyage": "Vũng Tàu", "en.wikivoyage": "Vung Tau", "vi.wikipedia": ["Vũng Tàu"]}),
    ("ho_tram", True, {"vi.wikipedia": ["Suối nước nóng Bình Châu", "Khu bảo tồn thiên nhiên Bình Châu – Phước Bửu"]}),
    ("con_dao", True, {"vi.wikivoyage": "Côn Đảo", "en.wikivoyage": "Con Dao", "vi.wikipedia": ["Côn Đảo", "Nhà tù Côn Đảo", "Vườn quốc gia Côn Đảo"]}),
    ("dong_nai", True, {"en.wikivoyage": "Cat Tien National Park", "vi.wikivoyage": "Biên Hòa", "vi.wikipedia": ["Vườn quốc gia Cát Tiên", "Núi Chứa Chan", "Văn miếu Trấn Biên"]}),
    ("tay_ninh", True, {"vi.wikivoyage": "Tây Ninh", "en.wikivoyage": "Tay Ninh", "vi.wikipedia": ["Núi Bà Đen", "Tòa Thánh Tây Ninh", "Hồ Dầu Tiếng"]}),
    ("soc_trang", True, {"vi.wikivoyage": "Sóc Trăng", "en.wikivoyage": "Soc Trang", "vi.wikipedia": ["Chùa Dơi", "Chùa Đất Sét", "Lễ hội Ok Om Bok"]}),
    ("vinh_long", True, {"vi.wikivoyage": "Vĩnh Long", "en.wikivoyage": "Vinh Long", "vi.wikipedia": ["Văn Thánh Miếu Vĩnh Long", "Vĩnh Long"]}),
    ("ben_tre", True, {"vi.wikivoyage": "Bến Tre", "en.wikivoyage": "Ben Tre", "vi.wikipedia": ["Cồn Phụng", "Kẹo dừa", "Bến Tre"]}),
    ("tra_vinh", True, {"vi.wikivoyage": "Trà Vinh", "en.wikivoyage": "Tra Vinh", "vi.wikipedia": ["Ao Bà Om", "Chùa Âng", "Trà Vinh"]}),
    ("sa_dec", True, {"vi.wikivoyage": "Sa Đéc", "en.wikivoyage": "Sa Dec", "vi.wikipedia": ["Sa Đéc", "Vườn quốc gia Tràm Chim", "Xẻo Quýt"]}),
    ("my_tho", True, {"vi.wikivoyage": "Mỹ Tho", "en.wikivoyage": "My Tho", "vi.wikipedia": ["Mỹ Tho", "Chùa Vĩnh Tràng", "Cù lao Thới Sơn"]}),
    ("ca_mau", True, {"vi.wikivoyage": "Cà Mau", "en.wikivoyage": "Ca Mau", "vi.wikipedia": ["Mũi Cà Mau", "Vườn quốc gia U Minh Hạ", "Vườn quốc gia Mũi Cà Mau"]}),
    ("bac_lieu", True, {"vi.wikivoyage": "Bạc Liêu", "en.wikivoyage": "Bac Lieu", "vi.wikipedia": ["Nhà Công tử Bạc Liêu", "Dạ cổ hoài lang", "Bạc Liêu"]}),
    ("chau_doc", True, {"vi.wikivoyage": "Châu Đốc", "en.wikivoyage": "Chau Doc", "vi.wikipedia": ["Miếu Bà Chúa Xứ Núi Sam", "Rừng tràm Trà Sư", "Núi Cấm", "Châu Đốc"]}),
    ("ha_tien", True, {"vi.wikivoyage": "Hà Tiên", "en.wikivoyage": "Ha Tien", "vi.wikipedia": ["Hà Tiên", "Quần đảo Hải Tặc"]}),
    ("nam_du", True, {"vi.wikipedia": ["Quần đảo Nam Du"]}),
]
LICENSE = "CC BY-SA 4.0"


def api(site, params):
    url = "https://%s.org/w/api.php?%s" % (site, urllib.parse.urlencode(dict(params, format="json",
                                                                              formatversion=2)))
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as err:
            if err.code != 429 or attempt == 4:
                raise
            wait = int(err.headers.get("Retry-After") or 0) or 15 * (2 ** attempt)
            print("      429, chờ %ds..." % wait, flush=True)
            time.sleep(wait)


def fetch(site, title):
    """Trả (tiêu đề thật, revid, text thuần) hoặc None nếu bài không tồn tại."""
    d = api(site, {"action": "query", "prop": "extracts|revisions", "rvprop": "ids", "explaintext": 1,
                   "exsectionformat": "wiki", "redirects": 1, "titles": title})
    pages = d.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing") or not pages[0].get("extract"):
        return None
    p = pages[0]
    return p["title"], (p.get("revisions") or [{}])[0].get("revid"), p["extract"]


def is_stub(got):
    """Trang định hướng hoặc quá ngắn thì không dùng được làm tài liệu."""
    return "(định hướng)" in got[0] or len(got[2]) < 400


def clean(text):
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return text.strip()


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    mpath = os.path.join(OUT, "manifest.json")
    manifest = json.load(open(mpath, encoding="utf-8"))["docs"] if os.path.exists(mpath) else []
    in_kb_now = {did: kb for did, kb, _ in DESTINATIONS}
    for m in manifest:                            # nơi trước đây chỉ có tài liệu, nay đã vào kho dữ liệu
        m["in_kb"] = in_kb_now.get(m["destination"], m["in_kb"])
    have = {m["file"] for m in manifest}
    jobs = [(did, in_kb, site, title, "%s%s.md" % (did, "" if i == 0 else "_%d" % (i + 1)))
            for did, in_kb, titles in DESTINATIONS for site, tt in titles.items()
            for i, title in enumerate(tt if isinstance(tt, list) else [tt])]
    for did, in_kb, site, title, fname in jobs:
        if "%s/%s" % (site.replace(".", "_"), fname) in have:
            continue
        time.sleep(3)                         # lịch sự với API (tránh 429)
        try:
            got = fetch(site, title)
            for kind in ("thành phố", "quận", "thị xã", "huyện", "tỉnh"):      # trang định hướng -> tìm đúng bài
                if not got or not is_stub(got):
                    break
                time.sleep(3)
                got = fetch(site, "%s (%s)" % (title, kind)) or got
        except Exception as err:
            print("  LỖI %-14s %-12s %s" % (site, did, err))
            continue
        if not got or is_stub(got):
            print("  --  %-14s %-12s không có bài '%s'" % (site, did, title))
            continue
        real_title, revid, text = got
        text = clean(text)
        url = "https://%s.org/wiki/%s" % (site, urllib.parse.quote(real_title.replace(" ", "_")))
        folder = os.path.join(OUT, site.replace(".", "_"))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, fname)
        header = ("---\ndestination: %s\nin_kb: %s\nsource: %s\ntitle: %s\nurl: %s\nrevision: %s\n"
                  "license: %s\nretrieved: %s\n---\n\n" % (did, str(in_kb).lower(), site, real_title, url,
                                                            revid, LICENSE, date.today().isoformat()))
        with open(path, "w", encoding="utf-8") as f:
            f.write(header + text + "\n")
        manifest.append({"destination": did, "in_kb": in_kb, "source": site, "title": real_title,
                         "url": url, "revision": revid, "license": LICENSE, "chars": len(text),
                         "file": os.path.relpath(path, OUT).replace("\\", "/")})
        print("  OK  %-14s %-12s %6d ký tự  %s" % (site, did, len(text), real_title), flush=True)
        with open(mpath, "w", encoding="utf-8") as f:     # lưu dần -> chạy lại không tải lại
            json.dump({"retrieved": date.today().isoformat(), "license": LICENSE, "docs": manifest}, f,
                      ensure_ascii=False, indent=1)
    with open(mpath, "w", encoding="utf-8") as f:
        json.dump({"retrieved": date.today().isoformat(), "license": LICENSE, "docs": manifest}, f,
                  ensure_ascii=False, indent=1)
    print("\nTổng: %d tài liệu, %d ký tự -> %s" % (len(manifest), sum(m["chars"] for m in manifest), OUT))


if __name__ == "__main__":
    main()
