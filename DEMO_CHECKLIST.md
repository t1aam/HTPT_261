# Checklist demo Travel Agent (nhom_09_travel)

## Trước giờ demo (15 phút)
1. Cắm sạc laptop, kết nối mạng (Wi-Fi trường hoặc phát 4G dự phòng).
2. Bấm đúp `start_replicas.cmd` (2 bản sao A/B) hoặc `start_agent.cmd` (1 bản). File này tự mở Ollama, nạp model, kiểm tra mạng tới Registry/Broker/Open-Meteo rồi chạy agent.
   Chờ tới khi thấy dòng `registry.register http=200`.
3. Mở cửa sổ thứ hai trong thư mục `thư mục repo` để chạy `python demo.py ...`.
4. Chạy `python demo.py health` → phải thấy `/health status ok` và `Registry status ONLINE`.
5. Nhờ **nhóm 13 (Weather)**, **nhóm 10 (News)**, **nhóm 8 (Food)** bật agent và đăng ký Registry, rồi hỏi họ agent_id và tên capability.
   Agent tự tìm họ theo nhiều tên capability (vd. `weather_forecast`, `forecast`, `weather`...) và theo domain (`weather`/`news`/`food`).
   Nếu tên của họ khác hẳn thì đặt biến môi trường trước khi chạy, ví dụ `set WEATHER_CAPABILITIES=ten_cua_ho`.
   Có họ thì phối hợp ≥ 3 nhóm là thật; không có thì agent tự dùng nguồn dự phòng (Open-Meteo, RSS).
   Nhóm 4 (Planner) có thể sẽ gọi sang agent mình: capability `travel_plan`, nhận `{"text": "..."}` hoặc input có cấu trúc.

## Thứ tự demo (bám rubric slide 13)

| # | Lệnh | Rubric | Điểm cần nói |
|---|---|---|---|
| 1 | `python demo.py health` | Communication 15%, Discovery 10% | Agent là network service độc lập: Agent Card, heartbeat 10s / TTL 30s, nhận tin qua Broker (pull) |
| 2 | `python demo.py plan` | Coordination 15%, DS design 10% | Một yêu cầu đi qua Broker. Agent gọi **song song** news agent của nhóm khác + Open-Meteo + RSS. Phát hiện tin của `tin_tuc` không liên quan nên tự chuyển nguồn. Phần **TRACE** dựng lại đường đi theo `trace_id` |
| 3 | `python demo.py dup` | Reliability 15% | Gửi 2 lần cùng `message_id`: Broker báo `duplicate=True`, agent chỉ xử lý 1 lần. Response có id cố định (uuid5) nên gửi lại cũng an toàn (idempotent) |
| 4 | `python demo.py peerdown` | Reliability 15% | Provider #1 chết, agent failover sang provider kế tiếp rồi sang nguồn công khai, vẫn `status=ok` |
| 5 | `python demo.py apidown` | Reliability 15% | API sập: memory cũ (stale), rồi **circuit breaker mở** (không gọi lại API đang chết), rồi khí hậu nội bộ. Mỗi bước ghi rõ nguồn |
| 6 | `python demo.py learn` | Knowledge exchange 10% | Agent khác dạy kiến thức: memory lưu nguồn gốc, version, TTL, confidence. Bản cũ hơn đến sau bị từ chối (`kept_old_higher_version`) |
| 7 | `python demo.py offline` | Reliability 15% | Tắt agent (Ctrl+C), gửi tin, bật lại `start_agent.cmd`: Broker vẫn giữ tin, agent nhận và trả lời |
| 8 | `python travel_agent.py ask "Mình muốn đi chơi vài hôm"` | Domain 15% | Câu mơ hồ thì hỏi lại kèm gợi ý. Thử thêm: `"Viết thơ mùa thu"` (từ chối), `"Tư vấn đi Paris"` (nói thẳng không có dữ liệu, không bịa) |
| 9 | `python demo.py crash` (tắt agent khi thấy ĐÃ GỬI rồi bật lại) | Reliability 15% | Tin đã ghi đĩa + ACK; agent chết giữa chừng vẫn trả lời sau khi bật lại (`inbox.recover`) |
| 10 | `python demo.py deadline` | Reliability, DS design | Tin đến muộn -> `expired`; bên gọi chờ 6 s -> trả bản rút gọn kịp giờ |
| 11 | `python demo.py conflict` | Consistency, DS design | 2 nguồn thời tiết mâu thuẫn -> phát hiện, chọn phương án an toàn, nói rõ |
| 12 | `python demo.py converge` | Knowledge exchange 10% | Lamport: cập nhật đến theo thứ tự nào cũng cùng kết quả |
| 13 | `start_replicas.cmd` + `python tools_watch_replicas.py 120`, tắt cửa sổ leader | DS design, Final | Bản dự phòng lên thay sau ~45 s, tin gửi trong lúc đó không mất |
| 14 | `python examples/hoi_agent.py "Ninh Bình có gì hay, đi từ Hà Nội bằng gì"` rồi `"Sa Pa có lễ hội gì"` | Domain 15%, Knowledge 10% | RAG: tìm trong 235 tài liệu Wikivoyage/Wikipedia (tìm lai BM25 + vector bge-m3), trả lời có số nguồn `[n]` + URL. Tài liệu không có thì nói thẳng là chưa có, không bịa |

| 15 | `python examples/hoi_agent.py "gợi ý 34 tỉnh thành"` | Domain 15% | Bảng đủ 34 tỉnh thành (sau sáp nhập), kèm số ngày và khoảng giá. Bảng do code in, không qua LLM nên dưới 1 s |
| 16 | `python examples/hoi_agent.py "đi xuyên Việt 14 ngày 2 người 40 triệu"`, rồi `"từ Sài Gòn đi Măng Đen 4 ngày 2 người"` | Domain 15% | Lộ trình nhiều chặng; giá đổi theo nơi xuất phát, phương tiện, mùa và mức chi |

## Trạng thái kết nối hạ tầng (theo `infra-guide.pdf`)

| Nhóm hạ tầng | Trạng thái | Minh chứng |
|---|---|---|
| Registry (nhóm 3) | ✅ Đăng ký, heartbeat 10s, discover theo capability và domain | `demo.py health` → `ONLINE` |
| Broker (nhóm 1) | ✅ Pull mode, send/receive/ACK, chống trùng, giao lại khi chưa ACK | `demo.py plan`, `demo.py dup` |
| Identity (nhóm 16) | ✅ client_credentials, resource `urn:mi4304:staging:broker`, tự refresh, xử lý 401. ID `nhom_09_travel` lấy JWT được (14/12) | `python travel_agent.py auth` |
| Observability (nhóm 11) | ✅ Theo mục 5 infra-guide: gửi `X-Trace-Id` (hex) ở mọi lần gọi Broker, giữ nguyên `trace_id`/`message_id` xuyên suốt, không log token/secret | `demo.py trace <id>` dựng lại request |

Model chính: **gemini-3.1-flash-lite**, vừa đọc hiểu câu hỏi (HUONG_DAN §10.10) vừa viết câu trả lời (§10.7). Dự phòng chạy trên máy: **travel-qwen-v2** đọc hiểu khi Gemini quá 5 s hoặc lỗi, **travel-writer-v3** viết (§10.6). Ngân sách viết 12 s, quá thì trả bản nháp. Chỉ dùng local: `set NLU_MODEL=local` và `set ANSWER_MODEL=travel-writer-v3`.
**Tắt game và app nặng GPU trước khi demo**: lúc đang chạy game, model dự phòng chậm khoảng 3 lần và có thể quá giờ viết.
Hỏi đáp mở (`travel_qa`) dùng RAG: chỉ mục `rag_index/` (5266 đoạn từ 235 tài liệu, HUONG_DAN §10.8, §10.9). Lúc khởi động agent tự nạp chỉ mục + model embedding `bge-m3` (log `rag.warm ok=True`).

## Số liệu để trình bày (Domain & knowledge)
- Fine-tune Qwen2.5-1.5B (LoRA SFT + DPO) trên GPU laptop. Kết quả trên 50 câu test không có trong dữ liệu train:
  intent đúng **84%** (base 14%, v1 70%), điểm đến **98%**, slot bịa **2** (v1 là 9), từ chối câu ngoài phạm vi **100%**, log-loss **0.034** (base 0.291).
- Gemini so với Qwen ở phần đọc hiểu, 75 câu test: đúng hết mọi mục **68/75** so với **51/75**, đổi lại chậm hơn khoảng 2 s (§10.10).
- Số liệu (giá, khoảng cách, thời tiết) do code và tool tính. LLM chỉ hiểu câu hỏi và diễn đạt. Có guard chặn bịa tên, bịa tiền, nói sai ngân sách.
- Nguồn dữ liệu: kho riêng 69 điểm đến, 509 điểm tham quan ở đủ 34 tỉnh thành (có tọa độ, khu, buổi), bản đồ OSM/OSRM, khí hậu NASA POWER, Open-Meteo (dự báo thật), RSS VnExpress Du lịch, agent các nhóm khác.

## Câu hỏi có thể bị hỏi
- **Giá lấy ở đâu?** Là ước tính theo mô hình chi phí (`pricing.py`): vé theo quãng đường thật từ OSRM, phòng/ăn/đi lại theo 5 mức, nhân hệ số mùa và độ đắt của từng nơi. Một số vé và tuyến đã đối chiếu giá 2026, phần còn lại do nhóm soạn. Agent luôn đưa khoảng thấp–cao và nói "khoảng".
- **Sao dùng cả Gemini lẫn Qwen?** Gemini là model chính vì đo trên cùng bộ câu test thì hơn ở cả đọc hiểu lẫn viết. Qwen tự fine-tune là dự phòng: API ngoài chậm, hết quota hoặc mất mạng thì agent vẫn trả lời. Mọi số liệu do code tính nên không phụ thuộc model.
- **Gemini hết quota thì sao?** Agent tự đếm lượt: gần hết thì Qwen đọc hiểu trước, Gemini để dành cho viết; hết hẳn thì Qwen làm hết và tự quay lại Gemini khi quota reset. Xem bằng `python travel_agent.py quota` (HUONG_DAN §10.11).
- **Có fine-tune Gemini không?** Chưa. Đang dùng prompt có ví dụ + RAG. Bộ dữ liệu theo định dạng Vertex AI đã chuẩn bị sẵn (`training/data_gemini/`), chưa chạy train vì cần tài khoản Google Cloud có thanh toán.
- **Dữ liệu train ở đâu ra?** Dữ liệu tổng hợp (nói thật): 105 câu viết tay, 205 paraphrase, câu trả lời mẫu do model 7B viết rồi lọc tự động, 112 cặp DPO. Held-out tách theo nhóm câu gốc để tránh rò rỉ.
- **Identity/JWT?** Đã chạy thật với ID `nhom_09_travel`: lấy token bằng client_credentials, tự refresh, tự xử lý 401 (`identity_client.py`). `/health` hiện `broker_auth: jwt`.
- **Observability?** Mọi sự kiện ghi JSON có `trace_id` / `message_id` / `latency_ms` (`logs/travel_agent.jsonl`, `demo.py trace <id>`). Đang chờ contract của nhóm 11 để đẩy log sang.
- **Agent khác không online thì sao?** Thứ tự nguồn: agent nhóm khác → API công khai → memory cũ → kho nội bộ. Response luôn có `sources` và `degraded`.

## Sự cố lúc demo
- Mất mạng: agent vẫn trả lời bằng kho nội bộ (`status=partial`). Chuyển sang 4G.
- Ollama treo: agent tự chuyển sang rule-based (không cần LLM). Hoặc chạy lại `start_agent.cmd`.
- Quay về model v1: `set LLM_MODEL=travel-qwen` rồi chạy lại.
