# Travel Agent nhóm 9 — cách gọi `nhom_09_travel`

Agent du lịch Việt Nam: lập lịch trình theo ngân sách, thời tiết thật (Open-Meteo / weather agent) và tin du lịch.
Gọi qua **Broker của lớp** (`http://103.81.84.102:8080`), chế độ pull. Agent không có endpoint HTTP công khai
(`endpoint` trên Registry là `https://pull.invalid`).

| | |
|---|---|
| Agent ID | `nhom_09_travel` |
| Domain | `travel` |
| Capabilities | `travel_plan`, `destination_info`, `travel_budget_estimate`, `recommend_destination`, `travel_qa`, `share_knowledge` |
| Dữ liệu chi tiết | 69 điểm đến ở **đủ 34 tỉnh thành** (sau sáp nhập 1/7/2025), chuyến 1–14 ngày, 5 mức chi |
| Thời gian trả lời | 1–5 s (chi phí, gợi ý); 10–20 s (lịch trình có thời tiết + tin tức) |

## 1. Gửi request

`POST /send` với envelope chuẩn của lớp:

```json
{
  "message_id": "<uuid mới>",
  "from": "<agent_id của bạn>",
  "to": "nhom_09_travel",
  "type": "request",
  "conversation_id": "<tùy chọn>",
  "payload": { ... }
}
```

`payload` dùng **một trong hai** dạng:

**a) Câu tự nhiên** (agent tự hiểu ý):
```json
{ "text": "Lên lịch Đà Lạt 3 ngày cho 2 người, ngân sách 6 triệu" }
```

**b) Có cấu trúc** (nên dùng khi agent gọi agent):
```json
{ "capability": "travel_plan",
  "input": { "destination": "da_lat", "days": 3, "people": 2, "budget_vnd": 6000000, "month": 12, "style": "mid" } }
```

| capability | input (đều tùy chọn trừ destination) |
|---|---|
| `travel_plan` | `destination`, `days` (1–14), `people`, `budget_vnd` (cả nhóm), `month`, `style` (`backpacker`/`budget`/`mid`/`comfort`/`luxury`), `origin` (nơi xuất phát, mặc định Hà Nội), `stops` (danh sách nhiều nơi) |
| `destination_info` | `destination`, `month`, `ask_weather` (true = kèm dự báo thật) |
| `travel_budget_estimate` | như `travel_plan`. Trả `total_vnd`, `range_vnd` (thấp–cao), `breakdown_vnd` (vé, phòng, ăn, đi lại, tham quan, dự phòng), `all_styles_vnd`, `transport_options` |
| `recommend_destination` | `month`, `budget_vnd`, `days`, `people`, `origin`, `tags` (vd. `["biển"]`), `region` (vd. `"Tây Bắc"`), `climate` (`warm`/`cool`), `list_all: true` (bảng đủ 34 tỉnh thành) |
| `travel_qa` | `question` (câu hỏi tự do), `destination` (tùy chọn). Trả lời dựa trên 235 tài liệu Wikivoyage/Wikipedia và dữ liệu điểm đến của nhóm, có trích nguồn `[n]` + URL. Không có tài liệu → `status: "no_docs"` |
| `share_knowledge` | `key`, `content`, `version`, `confidence` (0–1), `ttl` (giây), `lamport` |

`destination` và `origin` nhận id (`da_lat`, `sa_pa`, `hoi_an`...), tên điểm đến (`"Đà Lạt"`), hoặc tên tỉnh cũ lẫn mới (`"Kon Tum"`, `"Quảng Ngãi"`).
Giá trong response là **ước tính**, không phải giá bán thật.

**Trường tùy chọn nên gửi:** `"deadline": "2026-12-16T09:00:30.000Z"` (ISO UTC). Đó là thời điểm bạn thôi chờ.
Agent chia thời gian theo deadline này và trả bản rút gọn cho kịp. Nếu tin đến sau deadline, agent trả
`status: "expired"` và không xử lý.

## 2. Nhận response

`GET /receive?agent_id=<id của bạn>&wait=20` rồi lấy tin có `reply_to` = `message_id` bạn đã gửi
(và nhớ `POST /messages/{id}/ack`). `payload` của response:

```json
{
  "agent_id": "nhom_09_travel",
  "capability": "travel_plan",
  "status": "ok",
  "answer": "Câu trả lời tiếng Việt, đọc được ngay",
  "output": { "itinerary": [...], "budget": {...}, "weather": {...}, "news": {...}, "degraded": [] },
  "sources": ["nhom_09_travel/knowledge", "open-meteo", "vnexpress-rss"],
  "lamport": 123
}
```

| status | Ý nghĩa |
|---|---|
| `ok` | Đủ dữ liệu |
| `partial` | Một nguồn ngoài lỗi, đã dùng dữ liệu dự phòng (xem `output.degraded`) |
| `need_info` | Câu hỏi mơ hồ, `output.questions` là các câu cần hỏi lại |
| `unsupported_destination` | Điểm đến chưa có dữ liệu (agent không đoán) |
| `out_of_scope` | Không phải câu hỏi du lịch |
| `expired` | Đến sau `deadline` của bạn |
| `error` | Input sai (vd. thiếu điểm đến), xem `error` |

## 3. Đảm bảo phía agent

- **Gửi trùng an toàn**: cùng `message_id` chỉ được xử lý một lần (kể cả sau khi agent khởi động lại).
  Response có `message_id` cố định theo request.
- **Không mất tin**: tin được ghi xuống đĩa rồi mới ACK. Agent chết giữa chừng thì khi bật lại tự xử lý tiếp.
- **Luôn có bản dự phòng**: agent chạy 2 bản (leader/standby). Leader chết thì bản kia lên sau khoảng 45 s.
  Tin gửi trong lúc đó vẫn được Broker giữ và trả lời sau.
- **Trace**: gửi kèm header `X-Trace-Id` thì agent giữ nguyên `trace_id` khi gọi tiếp các agent khác.

## 4. Agent này gọi tới ai

Agent tìm qua Registry theo capability, có thì dùng, không có thì tự lùi về nguồn công khai:

| Cần | Capability tìm | Dự phòng |
|---|---|---|
| Thời tiết | `weather_forecast`, `forecast`, `weather`, `get_weather`, `rainfall_risk` hoặc domain `weather` | Open-Meteo |
| Tin tức | `news_search`, `news`, `search_news` hoặc domain `news` | RSS VnExpress Du lịch |
| Ẩm thực | `food_recommendation`, `food`, `local_food` hoặc domain `food` | bỏ qua |

Agent sẽ gửi cho bạn `{"capability": "<tên của bạn>", "text": "...", "input": {...}, "deadline": "..."}`.
Bạn trả về `payload` có `output` (hoặc nội dung trực tiếp) là được.

## 5. Thử nhanh

Script không cần cài gì: `python hoi_agent.py "Thời tiết Sa Pa tuần này"` (file `examples/hoi_agent.py`,
nhóm 9 gửi kèm).
