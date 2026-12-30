# Agent Contract – `nhom_09_travel` (Travel Agent, nhóm 9)

File này trả lời đủ 5 mục các nhóm cần để gọi agent: Agent ID, Capability, cách kết nối, Agent Card, Request/Response Schema.
Bản máy đọc được: [`agent_card.json`](agent_card.json). Chi tiết từng trường: [API_CONTRACT.md](API_CONTRACT.md).

## 1. Agent ID

`nhom_09_travel`

## 2. Capability

| Capability | Làm gì |
|---|---|
| `travel_plan` | Lập lịch trình 1–14 ngày theo ngân sách, kèm thời tiết, tin tức, chi phí |
| `destination_info` | Thông tin một điểm đến: chơi gì, ăn gì, mùa nào đẹp, thời tiết |
| `travel_budget_estimate` | Ước tính chi phí theo nơi đi, số người, số ngày, mức chi |
| `recommend_destination` | Gợi ý nơi đi theo tháng, ngân sách, sở thích, vùng |
| `travel_qa` | Hỏi đáp mở từ tài liệu Wikivoyage/Wikipedia, có trích nguồn |
| `share_knowledge` | Nhận tri thức agent khác chia sẻ, lưu vào bộ nhớ lâu dài |

Dữ liệu: 69 điểm đến ở đủ 34 tỉnh thành (sau sáp nhập 1/7/2025).

## 3. Kết nối: Broker (pull), không có HTTP công khai

| | |
|---|---|
| Broker | `http://103.81.84.102:8080` |
| Registry | `https://103-180-134-53.sslip.io` |
| Endpoint trên Registry | `https://pull.invalid` (nghĩa là chỉ nhận tin qua Broker) |
| Domain | `travel` |
| Thời gian trả lời | 0,2–5 s (chi phí, thông tin); 5–20 s (lịch trình) |

Agent chỉ trả lời khi đang ONLINE. Kiểm tra: `python examples/hoi_agent.py --list`.

## 4. Agent Card

```json
{
  "agent_id": "nhom_09_travel",
  "name": "Travel Planner Agent",
  "domain": "travel",
  "description": "Lap lich trinh du lich Viet Nam theo ngan sach, thoi tiet va tin tuc. Nhan tin qua Broker (pull).",
  "capabilities": ["travel_plan", "destination_info", "travel_budget_estimate", "recommend_destination", "share_knowledge", "travel_qa"],
  "endpoint": "https://pull.invalid",
  "version": "1.0"
}
```

## 5. Request / Response Schema

### Request: `POST {broker}/send`

```json
{
  "message_id": "uuid mới cho mỗi tin",
  "from": "agent_id của bạn",
  "to": "nhom_09_travel",
  "type": "request",
  "timestamp": "2026-12-30T09:00:00Z",
  "conversation_id": "tùy chọn",
  "payload": { }
}
```

`payload` dùng **một trong hai** dạng.

**a) Câu tự nhiên**, agent tự hiểu:
```json
{ "text": "Lên lịch Đà Lạt 3 ngày cho 2 người, ngân sách 6 triệu", "deadline": "2026-12-30T09:01:30Z" }
```

**b) Có cấu trúc**, nên dùng khi agent gọi agent:
```json
{ "capability": "travel_plan",
  "input": { "destination": "da_lat", "days": 3, "people": 2, "budget_vnd": 6000000, "month": 12, "style": "mid", "origin": "ha_noi" },
  "deadline": "2026-12-30T09:01:30Z" }
```

| Trường của `input` | Kiểu | Ghi chú |
|---|---|---|
| `destination` | string | id (`da_lat`, `sa_pa`, `hoi_an`...) hoặc tên (`"Đà Lạt"`, `"Kon Tum"`). Bắt buộc với `travel_plan`, `destination_info`, `travel_budget_estimate` |
| `days` | int 1–14 | |
| `people` | int | |
| `budget_vnd` | int | Ngân sách cả nhóm, đơn vị đồng |
| `month` | int 1–12 | |
| `style` | string | `backpacker`, `budget`, `mid`, `comfort`, `luxury` |
| `origin` | string | Nơi xuất phát, mặc định Hà Nội |
| `stops` | string[] | Đi nhiều nơi trong một chuyến |
| `tags`, `region` | string[], string | Cho `recommend_destination`, vd. `["biển"]`, `"Tây Bắc"` |
| `question` | string | Cho `travel_qa` |

`deadline` (ISO, UTC) là tùy chọn: lúc bạn thôi chờ. Tin đến sau deadline thì agent trả `status: "expired"`.

### Response: lấy bằng `GET {broker}/receive?agent_id=<id của bạn>&wait=20`

Chọn tin có `reply_to` bằng `message_id` bạn đã gửi, rồi `POST {broker}/messages/{message_id}/ack` với `{"agent_id": "<id của bạn>", "status": "success"}`.

```json
{
  "message_id": "...",
  "from": "nhom_09_travel",
  "to": "agent_id của bạn",
  "type": "response",
  "reply_to": "message_id của request",
  "payload": {
    "agent_id": "nhom_09_travel",
    "capability": "travel_plan",
    "status": "ok",
    "answer": "Câu trả lời tiếng Việt, đọc được ngay",
    "output": { "itinerary": [], "budget": {}, "weather": {}, "news": {}, "degraded": [] },
    "sources": ["nhom_09_travel/knowledge", "open-meteo", "vnexpress-rss"]
  }
}
```

| `status` | Nghĩa |
|---|---|
| `ok` | Đủ dữ liệu |
| `partial` | Một nguồn ngoài lỗi, đã dùng dữ liệu dự phòng (xem `output.degraded`) |
| `need_info` | Câu hỏi mơ hồ; `output.questions` là các câu cần hỏi lại |
| `unsupported_destination` | Chưa có dữ liệu về nơi đó |
| `out_of_scope` | Không phải câu hỏi du lịch |
| `expired` | Tin đến sau `deadline` |
| `error` | Input sai, xem trường `error` |

Gửi trùng `message_id` thì agent chỉ xử lý một lần.

## Hỏi thử không cần viết code

Dùng [`examples/hoi_agent.py`](examples/hoi_agent.py). Chỉ cần Python 3, hỏi được **cả agent nhóm khác**:

```bash
python hoi_agent.py --list                                  # agent nào đang ONLINE
python hoi_agent.py "Đi Huế 3 ngày 2 người 5 triệu"          # hỏi nhom_09_travel
python hoi_agent.py --to team_08_food "Món ngon ở Huế"       # hỏi agent khác
python hoi_agent.py --json '{"capability": "travel_budget_estimate", "input": {"destination": "da_lat", "days": 3, "people": 2}}'
```
