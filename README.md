# Travel Agent – Nhóm 9 (MI4304 Hệ thống phân tán)

Agent tư vấn du lịch Việt Nam. Agent nhận câu hỏi tiếng Việt qua **Message Broker** của lớp, tự tìm các agent khác qua **Registry** để lấy thời tiết và tin tức, rồi trả về lịch trình, chi phí hoặc gợi ý nơi đi.

- **ID trên hệ thống lớp:** `nhom_09_travel`
- **Dữ liệu:** 69 điểm đến ở đủ 34 tỉnh thành, chuyến 1–14 ngày, 5 mức chi tiêu
- **Model chính:** Gemini 3.1 Flash-Lite. Khi Gemini lỗi hoặc hết lượt, agent chuyển sang Qwen chạy trên máy

Ví dụ câu hỏi: `Đi Cao Bằng 3 ngày 2 người 5 triệu từ Hà Nội`, `Tháng 3 nên đi biển ở đâu`, `Hà Giang có món gì ngon`.

## ⚠️ Đọc trước khi chạy

**Không chạy agent bằng ID `nhom_09_travel` trên máy mình khi agent chính đang chạy.** Hai máy cùng ID sẽ giành tin của nhau trên Broker và có câu hỏi sẽ bị mất. Khi chạy thử, luôn đặt ID riêng:

```powershell
$env:AGENT_ID = "nhom_09_dev_tencuaban"
```

Mỗi lần mở cửa sổ PowerShell mới phải đặt lại. `start_agent.cmd` và `start_replicas.cmd` đăng ký lên Registry của lớp, chỉ dùng trên máy chạy demo.

## Chạy thử

### Cách 1: chỉ hỏi agent đang chạy
Không cần cài gì ngoài Python 3. Agent chính phải đang bật.
```powershell
python examples\hoi_agent.py
```

### Cách 2: chạy agent trên máy mình
Cần Python 3.12. Agent dùng thư viện chuẩn, riêng phần tìm tài liệu cần thêm `numpy` (thiếu thì tìm theo từ khóa).
```powershell
pip install numpy
$env:AGENT_ID = "nhom_09_dev_tencuaban"
python travel_agent.py chat
```
Chưa có model nào thì agent vẫn chạy: nó hiểu câu hỏi bằng luật từ khóa và trả lời theo mẫu có sẵn. Để câu trả lời tự nhiên hơn, thêm một hoặc cả hai:

| Thêm | Cách làm |
|---|---|
| Gemini | Tự tạo key ở [Google AI Studio](https://aistudio.google.com/apikey), rồi `$env:GEMINI_API_KEY = "..."`. Mỗi người dùng key riêng |
| Qwen trên máy | Cài [Ollama](https://ollama.com), chạy `ollama pull qwen2.5:3b`, rồi `$env:ANSWER_LOCAL_MODEL = "qwen2.5:3b"`. Nên có GPU; câu đầu tiên hay quá giờ vì phải nạp model, khi đó agent dùng mẫu có sẵn |
| Tìm tài liệu theo nghĩa | `ollama pull bge-m3`. Không có thì agent tìm theo từ khóa |

Hai model Qwen nhóm tự fine-tune (`travel-qwen-v2`, `travel-writer-v3`) nặng nên không có trong repo.

**Không commit key, secret hay file trong `agent-config`.** Lỡ đẩy lên thì phải thu hồi key đó ngay, xóa file là chưa đủ.

## Agent xử lý một câu hỏi như thế nào

```mermaid
flowchart TD
    U[Người dùng hoặc agent nhóm khác] -->|request| B[Message Broker]
    B --> I[inbox: ghi xuống đĩa, lọc tin trùng, rồi ACK]
    I --> N[Đọc hiểu: Gemini → Qwen → luật]
    N --> P[planner: chọn chức năng phù hợp]
    P --> K[Kho dữ liệu: điểm đến, chi phí, lịch trình]
    P --> T[Thời tiết: agent khác → Open-Meteo → bộ nhớ cũ → khí hậu]
    P --> S[Tin tức: agent khác → RSS VnExpress]
    P --> D[Tài liệu Wikivoyage, Wikipedia]
    K & T & S & D --> W[Viết câu trả lời: Gemini → Qwen → mẫu có sẵn]
    W --> G[guard: chặn số tiền, địa danh bịa]
    G -->|response| B
    B --> U
```

**Điều quan trọng nhất:** model chỉ đọc hiểu câu hỏi và diễn đạt. Giá tiền, quãng đường, lịch trình đều do code tính từ dữ liệu. Sau khi model viết xong, `guard_check` trong `llm.py` kiểm tra lại; câu nào có số hoặc địa danh lạ thì viết lại hoặc dùng bản mẫu.

## File nào làm gì

| File | Nhiệm vụ |
|---|---|
| **`travel_agent.py`** | Điểm chạy chính: các lệnh `run`, `chat`, `ask`, `quota`... |
| **`planner.py`** | Điều phối: chọn chức năng, gọi agent khác, lập lịch trình, ghép câu trả lời |
| `llm.py` | Gọi Gemini và Qwen, prompt, guard chống bịa |
| `gemini_quota.py` | Đếm lượt gọi Gemini, gần hết thì nhường Qwen |
| `knowledge.py`, `places.py` | Kho điểm đến, nhận ra địa danh trong câu tiếng Việt |
| `pricing.py` | Tính chi phí theo nơi đi, phương tiện, mùa, mức chi |
| `retrieval.py` | Tìm đoạn tài liệu liên quan trong `rag_index/` (RAG) |
| `external.py` | Open-Meteo và RSS, dùng khi không có agent nhóm khác |
| `config.py` | Mọi cấu hình, đổi được bằng biến môi trường |

**Phần hệ phân tán** (nên đọc khi chuẩn bị trả lời thầy):

| File | Nội dung |
|---|---|
| `broker_client.py` | Gửi, nhận, ACK, gửi lại khi lỗi mạng, chờ đúng response của mình |
| `registry_client.py` | Đăng ký, heartbeat 10 giây, tìm agent theo chức năng |
| `identity_client.py` | Đổi `client_secret` lấy JWT để gọi Broker |
| `inbox.py` | Ghi tin xuống đĩa trước khi ACK: agent chết giữa chừng vẫn làm tiếp được |
| `replica.py` | Chạy 2 bản, bản chính chết thì bản phụ lên thay |
| `lamport.py` | Đồng hồ logic, sắp thứ tự sự kiện không cần giờ máy |
| `memory.py` | Bộ nhớ lâu dài, xử lý khi hai nguồn mâu thuẫn |
| `obs.py` | Ghi log JSON theo `trace_id` vào `logs/` |

## Demo các tình huống

Bật agent ở một cửa sổ (`python travel_agent.py run`), rồi ở cửa sổ khác **đặt cùng `AGENT_ID`** và chạy `python demo.py <tên>`:

| Tên | Cho thấy |
|---|---|
| `plan` | Một câu hỏi đi qua Broker, phối hợp nhiều nguồn, kèm đường đi theo `trace_id` |
| `dup` | Gửi trùng 2 lần nhưng chỉ xử lý 1 lần |
| `peerdown` | Agent nhóm khác chết thì chuyển nguồn dự phòng |
| `apidown` | API thời tiết sập, agent vẫn trả lời |
| `crash` | Agent chết giữa lúc xử lý, bật lại làm tiếp |
| `deadline` | Bên gọi cần gấp thì trả bản rút gọn cho kịp |
| `conflict` | Hai nguồn thời tiết mâu thuẫn |
| `converge` | Cập nhật đến sai thứ tự vẫn ra cùng kết quả |

Chạy `python demo.py` không kèm tên để xem đủ danh sách.

## Muốn sửa thì vào đâu

| Muốn | Sửa ở |
|---|---|
| Đổi model, thời gian chờ, giới hạn lượt gọi | `config.py` hoặc biến môi trường (`NLU_MODEL`, `ANSWER_MODEL`, `GEMINI_RPD`...) |
| Chỉ dùng model trên máy | `$env:NLU_MODEL="local"; $env:ANSWER_MODEL="qwen2.5:3b"` |
| Sửa giọng văn câu trả lời | `SYSTEM_PROMPT`, `guide_prompt` trong `llm.py` |
| Sửa điểm đến | `data/destinations*.json` |
| Sửa cách tính tiền | `pricing.py` |
| Thêm chức năng mới | Viết hàm `cap_...` và thêm vào `CAPS` trong `planner.py`, khai báo ở `CAPABILITIES` trong `config.py` |

Nhóm khác muốn gọi agent mình thì xem [API_CONTRACT.md](API_CONTRACT.md).

## Giới hạn hiện tại

- Giá là **ước tính**, phần lớn do nhóm tự soạn, chỉ đối chiếu thực tế một số tuyến xe, vé bay và vé tham quan.
- Agent không nhớ câu trước: mỗi câu hỏi phải ghi đủ nơi đi, số ngày, số người.
- Guard chặn được số và tên lạ, nhưng không bắt được trường hợp dùng đúng số mà sai ý.
- Một câu thường mất 5–15 giây, tùy tốc độ Gemini.

## Giấy phép

Code theo [MIT](LICENSE). Nội dung trong `rag_index/` lấy từ Wikivoyage và Wikipedia theo [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), URL từng bài nằm trong `rag_index/chunks.jsonl`. Dữ liệu đường đi từ OpenStreetMap (OSRM), khí hậu từ NASA POWER, dự báo từ Open-Meteo.
