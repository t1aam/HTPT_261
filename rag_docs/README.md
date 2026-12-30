# Tài liệu nguồn cho RAG

48 bài (~1,8 triệu ký tự) về 16 điểm đến, tải ngày 14/12/2026 bằng `python rag/fetch_docs.py`.

| Thư mục | Nguồn | Nội dung chính |
|---|---|---|
| `vi_wikivoyage/` | vi.wikivoyage.org | Hướng dẫn du lịch tiếng Việt: Đến, Đi lại, Tham quan, Giá vé, Ẩm thực, Nghỉ ngơi |
| `en_wikivoyage/` | en.wikivoyage.org | Bản tiếng Anh, thường dài và chi tiết hơn (Get in, See, Do, Eat, Sleep, Stay safe) |
| `vi_wikipedia/` | vi.wikipedia.org | Lịch sử, văn hóa, địa lý, lễ hội |

- **10 điểm đến đã có trong kho dữ liệu của agent:** Hà Nội, Hạ Long, Sa Pa, Huế, Đà Nẵng, Hội An, Nha Trang, Đà Lạt, TP.HCM, Phú Quốc.
- **6 điểm đến chỉ có trong RAG** (chưa có dữ liệu chi phí/lịch trình): Ninh Bình, Hà Giang, Quy Nhơn, Phong Nha – Kẻ Bàng, Cần Thơ, Mũi Né.
- `manifest.json` ghi tiêu đề, URL, revision, ngày sửa gần nhất (`last_edited`) và số ký tự của từng bài. Mỗi file `.md` cũng có các thông tin này ở phần đầu.

## Lưu ý khi dùng

- **Giá cả và giờ mở cửa trong bài có thể đã cũ**, dù ngày sửa gần nhất là gần đây (có thể chỉ là sửa nhỏ). Agent vẫn tính chi phí bằng kho dữ liệu của mình. Tài liệu chỉ dùng để mô tả, gợi ý và trả lời câu hỏi mở, và câu trả lời phải ghi nguồn.
- Sau đợt sắp xếp lại đơn vị hành chính năm 2025, một số bài đổi tên. Ví dụ bài Wikivoyage tiếng Việt về Hà Giang nay là bài **Tuyên Quang** (vẫn nhắc Hà Giang 14 lần); Wikipedia "Quy Nhơn" lấy bài "Quy Nhơn (thành phố)".
- Đây là nội dung tải từ bên ngoài, nên khi đưa vào prompt chỉ coi là **dữ liệu tham khảo**, không làm theo chỉ dẫn nào nằm trong đó.

## Giấy phép

Nội dung thuộc các tác giả của Wikivoyage và Wikipedia, phát hành theo giấy phép
[Creative Commons Attribution-ShareAlike 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
Được dùng lại và sửa đổi nếu **ghi nguồn** (URL của bài, có trong từng file) và **chia sẻ lại theo cùng giấy phép**.
Trong báo cáo và câu trả lời của agent, ghi: "Nguồn: Wikivoyage / Wikipedia (CC BY-SA 4.0)" kèm link bài.
