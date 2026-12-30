# Thiết kế Travel Agent v3: tư vấn viên và thiết kế tour, bám barem MI4304

> Người đọc: 4 thành viên nhóm 9. Tài liệu căn cứ: `MI4304_BTL_AI_Agent_Intro.pptx` (rubric slide 13, milestones slide 12), `infra-guide.pdf`, `agent-team-guide.pdf`.
> Trạng thái lúc viết (08/12/2026): v2 đã chạy được (Registry, Broker, fine-tune NLU). Identity còn chờ client_secret, Observer chưa có contract.

## 0. Nguyên tắc thiết kế

1. **Mỗi tính năng có ích cũng phải là một tình huống phân tán.** Ví dụ: "tránh ngày mưa" thì hỏi agent thời tiết; "không vượt ngân sách" thì hỏi agent tài chính; "có lễ hội không" thì hỏi agent tin tức. Người dùng được tư vấn tốt hơn, và barem có minh chứng discover → delegate → combine → recover.
2. **LLM chỉ là một thành phần** (slide 4). Mọi số liệu (giá, khoảng cách, thời tiết) đều do code hoặc tool tạo ra. LLM chỉ hiểu câu hỏi, chọn tài liệu và diễn đạt. Câu trả lời phải qua guard chống bịa.
3. **Không phụ thuộc cứng vào nhóm khác.** Thứ tự lấy nguồn: agent nhóm khác (discover qua Registry) → API công khai → kho nội bộ. Response luôn ghi `sources` và `degraded`, để người chấm thấy agent đang ở mức suy giảm nào.

## 1. Kiến trúc

```
                 ┌──────────────── Travel Agent (team_09_travel) ─────────────────┐
 Broker (pull) ─►│ Interface: envelope chuẩn, dedup, ACK, idempotency cache       │◄─ /health /card /metrics
                 │      │                                                          │
                 │ Orchestrator: NLU → chọn capability → task graph có deadline     │
                 │      │  scatter/gather song song, partial result, compose, guard │
                 │      ├── Tour engine (code): khu vực, giờ mở cửa, quãng đường,   │
                 │      │     sở thích, nhịp độ, nhóm khách, ngân sách, phương án B │
                 │      ├── Knowledge: KB JSON (giá, geo) │ RAG corpus (Wikivoyage) │
                 │      │              Memory (nguồn gốc/TTL/version/confidence)    │
                 │      │              Session store theo conversation_id           │
                 │      ├── Provider layer: discover + xếp hạng + circuit breaker   │
                 │      │     peers (weather/news/finance/food) → API → nội bộ      │
                 │      └── Models: travel-qwen-v2 1.5B (NLU, đã fine-tune)        │
                 │                  qwen2.5:7b (trả lời có tài liệu) · bge-m3 (embed)│
                 └──────────────────────────────────────────────────────────────────┘
        Registry (T1) · Broker (T2) · Identity/JWT (T3) · Observer (T11) · agent các nhóm khác
```

## 2. Capabilities (hợp đồng công bố trong Agent Card và tài liệu)

| Capability | Input chính | Output | Gọi tới |
|---|---|---|---|
| `design_tour` (nâng cấp từ travel_plan) | `destinations[]` hoặc `region`, `days`, `month`/`dates`, `people`, `budget_vnd`, `interests[]` (ẩm thực, chụp ảnh, thiên nhiên...), `pace`, `group` (trẻ nhỏ, người già) | Lịch theo ngày và buổi, chi phí tách từng khoản, phương án B khi mưa, cảnh báo, nguồn | weather, news, finance, RAG |
| `revise_tour` (mới) | `conversation_id`, `change` ("đổi ngày 2 sang biển", "bớt đi bộ") | Tour mới kèm phần thay đổi | session store |
| `travel_qa` (mới) | `question`, `destination?` | Câu trả lời kèm `citations[]` | RAG, tools |
| `recommend_destination`, `travel_budget_estimate`, `destination_info` | giữ như cũ | | |
| `share_knowledge` (mở rộng) | `topic`: destination_profile / seasonality / events | Knowledge item có nguồn, version, TTL | Để nhóm khác **học từ mình** |

Response thống nhất: `{status: ok|partial|need_info|error, answer, data, sources[], degraded[], trace_id, contract_version}`.
Nhận cả `text` tự do lẫn payload có cấu trúc. Task dài thì gửi `type: progress` trước, `type: final` sau.

## 3. Ánh xạ barem

| Thành phần (tỷ trọng) | Đã có (v2) | Bổ sung v3 | Minh chứng khi demo |
|---|---|---|---|
| **Domain agent & knowledge (15%)** | KB 10 điểm đến, geo, lịch theo khu, NLU fine-tune (intent 84%) | RAG trên Wikivoyage (≥ 25 điểm đến, có trích nguồn), thời tiết và khí hậu thật (Open-Meteo), tour engine theo sở thích, nhóm khách, giờ mở cửa | 10 câu hỏi đa dạng đều có nguồn. Thiết kế tour nhiều điểm đến |
| **Communication & interoperability (15%)** | Envelope chuẩn, request/response, at-least-once | JSON Schema cho từng capability trong Agent Card, nhận text lẫn structured, `progress`/`final`, `conversation_id` nhiều lượt, version cho contract | Nhóm khác gọi bằng payload JSON và nhận output máy đọc được |
| **Discovery & protocol (10%)** | Register, heartbeat, discover news, failover | Discover mọi phụ thuộc theo capability. Xếp hạng provider theo status, độ trễ EWMA, lỗi gần đây. Cache danh bạ TTL 60s, discover lại khi lỗi. `/health` báo `degraded` | Log `provider.rank`. Tắt một provider thì agent tự chuyển |
| **Knowledge exchange / memory (10%)** | Memory có nguồn gốc, TTL, version, confidence, xử lý xung đột | Lưu kiến thức học từ agent khác (dự báo, tỷ giá, sự kiện). Hết hạn thì refresh. **Xung đột** giữa agent thời tiết và Open-Meteo: áp chính sách và nói rõ trong câu trả lời. `share_knowledge` phục vụ nhóm khác. Học sở thích từ phản hồi người dùng | Lệnh `memory` cho thấy item có source_agent, version, TTL. Kịch bản stale/conflict |
| **Coordination (15%)** | Gọi song song weather + news | `design_tour` làm coordinator, gọi **≥ 3 agent / 3 nhóm** theo task graph có deadline. Ghép kết quả: ngày mưa đổi sang điểm trong nhà, kiểm tra ngân sách với finance, chèn lễ hội từ news. Thiếu phần nào thì trả partial | Trace một request đi qua 3 nhóm. Câu trả lời ghi rõ đóng góp của từng nguồn |
| **Reliability / fault handling (15%)** | Retry giữ nguyên message_id, dedup, timeout, failover, fallback | Circuit breaker theo provider. Idempotency cache trả lại đúng response cho request trùng. Truyền deadline xuống từng hop. Cache API kiểu stale-while-revalidate. Nhãn `degraded[]`. **Script fault-injection** (DROP/DELAY/agent down) | Chạy script: agent down, timeout, duplicate, và agent vẫn trả lời trong hạn |
| **Distributed-system design (10%)** | Kiến trúc, log JSON có trace_id | Sơ đồ kiến trúc và sequence. Span (`parent_id`, hop) và timestamp/Lamport clock cho thứ tự nhân quả. Gửi trace tới Observer. `/metrics` (p50/p95, tỉ lệ lỗi, số lần retry). Chạy 2 instance (competing consumers) với memory dùng chung có khóa | Dựng lại request end-to-end. Tắt một instance, instance kia vẫn xử lý |
| **Final multi-agent challenge (10%)** | | Bộ test giả lập Instructor: câu hỏi lạ, payload structured, duplicate, agent down, timeout. Mục tiêu: luôn trả lời trong hạn | Báo cáo pass/fail của bộ test |

## 4. Luồng mẫu (gần với final challenge, slide 8)

> "Thiết kế tour 4 ngày Đà Nẵng – Hội An cho 2 người, tránh mưa, không vượt 10 triệu, có lễ hội thì báo."

```
1. NLU (1.5B)          → design_tour {destinations:[da_nang,hoi_an], days:4, people:2, budget:10tr}
2. Discover song song  → weather_forecast, news_search, finance_* (Registry, cache 60s)
3. Delegate song song, deadline 8s:
     weather agent ──(timeout)──► Open-Meteo ──(lỗi)──► khí hậu KB      [degraded nếu tới KB]
     news agent    ──(lỗi)─────► RSS du lịch lọc theo điểm đến
     finance agent ──(OK)──────► kiểm tra ngân sách / tỷ giá
4. RAG                 → đoạn Wikivoyage: di chuyển Đà Nẵng ↔ Hội An, ăn uống
5. Tour engine         → xếp theo khu và giờ mở cửa; ngày mưa đổi sang điểm trong nhà; chia ngân sách
6. Compose (7B) + guard → answer + sources[] + degraded[]
7. Memory              → dự báo (TTL 3h), tin (TTL 1 ngày), có nguồn gốc. Trace gửi Observer
```

## 5. Chiến lược model (có ích mà vẫn có phần tự train)

- **NLU:** giữ `travel-qwen-v2` 1.5B đã fine-tune. Nhanh, có số đo (intent 84%, slot bịa còn 2).
- **Trả lời có tài liệu:** dùng `qwen2.5:7b` (đã có trên máy, vừa GPU 12GB cùng model 1.5B và bge-m3), chỉ prompt kèm guard, không train.
- **v3 (tùy chọn, làm sau):** fine-tune 1.5B cho việc "trả lời bám tài liệu". Input là đoạn tài liệu kèm dữ liệu, output là câu trả lời có trích nguồn. Thêm DPO với câu sai là câu bịa ngoài tài liệu. Đạt thì bỏ được 7B và trả lời nhanh hơn.
- **Bộ đánh giá:** 100 câu hỏi đa dạng, chấm faithfulness (tỷ lệ ý có nguồn), citation, guard pass, độ trễ.

## 6. Lộ trình ưu tiên (trọng số barem × rủi ro)

| Ưu tiên | Việc | Mục barem | Ước tính |
|---|---|---|---|
| **P0** (tuần này) | Identity với secret thật, contract Observer, Agent Card có schema, script fault-injection | Comm, Reliability, DS design | 1 ngày |
| **P1** | Provider layer (xếp hạng, circuit breaker, Open-Meteo, RSS, degraded) và `design_tour` gọi ≥ 3 nhóm | Coordination, Reliability, Discovery (40%) | 1.5–2 ngày |
| **P2** | RAG `travel_qa` kèm 7B, corpus Wikivoyage | Domain (15%) và tính hữu ích | 1 ngày |
| **P3** | `revise_tour` và session, memory học/chia sẻ, xung đột, `/metrics`, span | Memory, DS design | 1 ngày |
| **P4** | Fine-tune v3 bám tài liệu, chạy 2 instance | Điểm cộng | 1–2 ngày |

## 7. Gợi ý phân công 4 người

- **A, hạ tầng và giao thức:** Identity, Observer, schema Agent Card, `/metrics`, span.
- **B, phối hợp và độ tin cậy:** provider layer, circuit breaker, fault-injection, bộ test final.
- **C, kiến thức:** corpus Wikivoyage, embedding, `travel_qa`.
- **D, tour engine và model:** `design_tour`, `revise_tour`, bộ đánh giá, fine-tune v3.

## 8. Rủi ro và cách xử lý

- **Nhóm khác offline lúc chấm.** Tối 08/12 Registry có 0 agent online. Giải pháp: luôn có fallback, và hẹn trước với nhóm Weather/News/Finance một buổi test chung, thống nhất tên capability. Mock agent chỉ dùng để test nội bộ, không trình bày như phối hợp thật.
- **GPU và độ trễ:** 7B Q4 (~4.7GB) + 1.5B (~1.6GB) + bge-m3 (~1.2GB) vừa 12GB. Câu trả lời dài mất khoảng 5–10s, vẫn trong timeout 90s.
- **Bản quyền:** Wikivoyage dùng giấy phép CC BY-SA, phải ghi nguồn trong câu trả lời và tài liệu. RSS chỉ dùng tiêu đề kèm link.
- **Mất mạng ở lớp:** cache lần gọi cuối, quay về kho nội bộ, ghi rõ `degraded`.
