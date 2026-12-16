"""Nhận diện địa danh trong câu tiếng Việt: 69 điểm đến, 34 tỉnh thành mới và tên tỉnh cũ trước sáp nhập.

Bỏ dấu rồi so chuỗi là không đủ khi có nhiều địa danh ("vịnh" / Vinh, "hạ long ăn gì" / Long An, "có to" / Cô Tô,
"hai phòng" / Hải Phòng), nên khớp theo TỪNG TỪ, trái sang phải, cụm dài trước, và có 3 mức chặt:
  thường : "Đà Lạt"    khớp cả khi gõ thiếu / sai dấu
  '~'    : "Hải Phòng~" nếu người dùng có gõ dấu thì dấu phải đúng
  '!'    : "Vinh!"      như trên, và khi gõ không dấu thì phải có từ dẫn phía trước ("đi vinh", "ở vinh")
Nơi đứng sau "từ", "xuất phát từ", "đang ở"... được đánh dấu là nơi xuất phát, không phải điểm đến.
"""

import re
import unicodedata

TRIGGER = {"di", "o", "tai", "den", "ra", "ve", "toi", "dao", "lich", "choi", "tham", "tinh", "pho", "quan", "vao",
           "len", "xuong", "tu", "trinh", "tour", "ghe", "dao"}
# từ đứng ngay sau làm mất nghĩa địa danh: "miền nam du lịch", "vịnh hạ long", "thái bình dương"
NEXT_BAN = {"nam du": {"lich", "khach", "xuan"}, "vinh": {"ha", "lan", "danh", "bai"}, "thai binh": {"duong"}}
PREV_BAN = {"hai phong": {"dat", "can", "thue", "lay"}, "binh duong": {"thai"}, "con dao": {"mua", "ban", "cay", "cai"}}
ORIGIN_1 = {"từ", "tu"}
ORIGIN_2 = {("xuat", "phat"), ("khoi", "hanh"), ("dang", "o"), ("song", "o"), ("minh", "o"), ("toi", "o"), ("em", "o"),
            ("nha", "o"), ("tao", "o"), ("gan",)}
MOVE = {"di", "den", "ra", "vao", "len", "xuong", "toi", "ve"}


def strip(s):
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower()


def _words(s):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", s).lower())


def _marks(w):
    """Tập ký tự + dấu của một từ, không phụ thuộc vị trí đặt dấu (hoà = hòa)."""
    return sorted(unicodedata.normalize("NFD", w))


class Finder:
    def __init__(self):
        self.index = {}              # từ đầu (bỏ dấu) -> [(các từ bỏ dấu, các từ có dấu, mức chặt, giá trị)]

    def add(self, name, value):
        level = {"~": 1, "!": 2}.get(name[-1], 0)
        raw = _words(name.rstrip("~!"))
        plain = [strip(w) for w in raw]
        if not plain:
            return
        if len(raw) == 1 and level == 0:
            level = 1                # tên một từ (Huế): có dấu thì phải đúng dấu
        self._put(plain, raw, level, value)
        joined = "".join(plain)      # viết liền: "phuquoc", "dalat"
        if len(plain) > 1 and len(joined) >= 5 and level < 2:
            self._put([joined], None, 0, value)

    def _put(self, plain, raw, level, value):
        items = self.index.setdefault(plain[0], [])
        if all(i[0] != plain for i in items):              # tên đăng ký trước thắng
            items.append((plain, raw, level, value))
            items.sort(key=lambda i: -len(i[0]))

    def _ok(self, words, plain, i, item):
        p, raw, level, _ = item
        n = len(p)
        if plain[i:i + n] != p:
            return False
        key = " ".join(p)
        nxt = plain[i + n] if i + n < len(plain) else ""
        prev = plain[i - 1] if i else ""
        if nxt in NEXT_BAN.get(key, ()) or prev in PREV_BAN.get(key, ()):
            return False
        if level == 0 or raw is None:
            return True
        span = words[i:i + n]
        if any(w != strip(w) for w in span):               # có gõ dấu -> dấu phải đúng
            return all(_marks(a) == _marks(b) for a, b in zip(span, raw))
        if level == 2:
            return i == 0 or prev in TRIGGER
        return True

    def find(self, text):
        """[(giá trị, là nơi xuất phát?, từ gốc)] theo thứ tự xuất hiện, không trùng."""
        words = _words(text or "")
        plain = [strip(w) for w in words]
        hits, i = [], 0
        while i < len(words):
            item = next((it for it in self.index.get(plain[i], ()) if self._ok(words, plain, i, it)), None)
            if not item:
                i += 1
                continue
            n = len(item[0])
            hits.append([i, i + n, item[3], " ".join(words[i:i + n])])
            i += n
        out = []
        for k, (a, b, val, span) in enumerate(hits):
            origin = (a >= 1 and words[a - 1] in ORIGIN_1
                      or a >= 2 and tuple(plain[a - 2:a]) in ORIGIN_2 or a >= 1 and (plain[a - 1],) in ORIGIN_2)
            # "Hà Nội đi Sa Pa": nơi đầu câu, ngay sau là động từ di chuyển + nơi khác
            if not origin and k == 0 and len(hits) > 1 and b < len(plain) and plain[b] in MOVE \
                    and hits[1][0] == b + 1 and (a == 0 or plain[a - 1] not in MOVE | {"choi", "lich"}):
                origin = True
            out.append((val, origin, span))
        seen, uniq = set(), []
        for val, origin, span in out:
            if val not in seen:
                seen.add(val)
                uniq.append((val, origin, span))
        return uniq
