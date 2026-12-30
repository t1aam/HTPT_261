# Xây dựng Travel Agent: kết nối Broker, Registry, dùng Qwen local

Môn Hệ thống phân tán (MI4304), Bài tập lớn Multi-Agent Distributed System.

Tài liệu nguồn (thư mục `Downloads/HTPT`):
- `MI4304_BTL_AI_Agent_Intro.pptx`: yêu cầu BTL, 6 milestone, rubric
- `MI4304_Distributed_Agent_Infrastructure_Teams.pptx`: 4 nhóm hạ tầng, Agent Card, Message Envelope
- `huong-dan-su-dung-broker.pdf`: Broker Team 2 (`http://103.81.84.102:8080`)
- `huong_dan_ket_noi_agent_registry.pdf`: Registry Team 1 (`https://103-180-134-53.sslip.io`)

---

## 0. Tổng quan kiến trúc

```
                         ┌───────────────────────────┐
                         │ Registry (Team 1)         │
          đăng ký +      │ Agent Card, heartbeat 10s │
          heartbeat ┌───►│ discover(capability)      │◄──── broker tra người nhận
                    │    └───────────────────────────┘
┌───────────────────┴──────────────┐
│  TRAVEL AGENT  (laptop)          │   POST /send, GET /receive, ACK
│                                  │──────────────────────────────►┌──────────────────┐
│  travel_agent.py  (điểm chạy)    │◄──────────────────────────────│ Broker (Team 2)  │
│  ├ broker_client.py  pull+ACK    │                               │ 103.81.84.102    │
│  ├ registry_client.py discover   │                               └───────┬──────────┘
│  ├ planner.py  phối hợp agent    │                                       │
│  ├ knowledge.py + data/*.json    │       ┌───────────┐  ┌─────────────┐  │
│  ├ memory.py  (provenance, TTL)  │       │ tin_tuc   │  │ weather_*   │◄─┘
│  ├ llm.py ──► Ollama + Qwen2.5   │       │ (tin tức) │  │ (nhóm khác) │
│  └ obs.py  log trace_id/latency  │       └───────────┘  └─────────────┘
│  HTTP 127.0.0.1:8010 /health     │
└──────────────────────────────────┘
```

**Điểm chính:** agent chỉ **gọi ra ngoài** (kéo tin từ broker) nên **không cần IP public** và không cần mở cổng. Endpoint đăng ký ở Registry là `https://pull.invalid`.

| Yêu cầu BTL | Đáp ứng ở đâu |
|---|---|
| Identity (agent_id, domain, capability) | `config.py` → `agent_card()` |
| Knowledge riêng | `data/destinations.json` (10 điểm gốc) + `data/destinations_vn.json` (59 điểm thêm), đủ 34 tỉnh thành, xem §10.9 |
| Network endpoint | Broker (pull) + HTTP `/invoke`, `/health` |
| Discovery | `registry_client.discover()`, Agent Card trên Registry |
| Learn / Memory | `memory.py` (source_agent, version, TTL, confidence) + capability `share_knowledge` |
| Coordination | `planner.cap_travel_plan`: gọi song song weather (qua Registry) + `tin_tuc` (qua Broker) |
| Fault tolerance | timeout, retry cùng message_id, dedup, failover provider, cache stale, fallback, `status: partial` |
| Observability | `obs.py` → `logs/travel_agent.jsonl` (message_id, trace_id, latency_ms) |
| LLM tự host | Ollama + Qwen2.5-1.5B (model `travel-qwen`), fine-tune LoRA tùy chọn |

---

## 1. Chuẩn bị

### 1.1 Python 3.12
```powershell
winget install --id Python.Python.3.12 -e --scope user
python --version       # mở cửa sổ PowerShell MỚI sau khi cài
```
> Lỗi `Python was not found ... Microsoft Store`: đó là alias giả của Windows. Mở PowerShell mới sau khi cài, hoặc tắt *App execution aliases* trong Settings.

### 1.2 Ollama (chạy LLM local)
```powershell
winget install --id Ollama.Ollama -e
ollama --version
```
Ollama tự chạy nền ở `http://127.0.0.1:11434` (biểu tượng ở khay hệ thống). Nếu chưa chạy: `ollama serve`.

### 1.3 Chọn agent_id
Theo mẫu `team_<số nhóm>_<tên>`, không dấu, không dấu cách, ví dụ **`team_08_travel`**.
Nhóm 9 dùng **`team_09_travel`** (đã đặt làm mặc định trong `config.py`).

### 1.4 Kiểm tra hạ tầng đang chạy
```powershell
curl.exe http://103.81.84.102:8080/healthz                  # -> ok
curl.exe https://103-180-134-53.sslip.io/v1/health          # -> {"status":"ok",...}
```

---

## 2. Bước 1: Kết nối Broker bằng agent mẫu (kiểm tra đường truyền)

Mục đích: xác nhận máy gửi và nhận được tin qua broker trước khi viết logic.

```powershell
cd $HOME\Downloads
$u = "https://raw.githubusercontent.com/binhtutotet123-coder/message-broker"
curl.exe -o agent.py "$u/main/examples/python/agent.py"

# Cửa sổ 1
$env:AGENT_ID="team_09_travel"; python agent.py poll
# Cửa sổ 2
$env:AGENT_ID="team_09_travel"; python agent.py send tin_tuc "tin du lich"
```
Thấy `nhận response ... từ tin_tuc` và `đã gửi ACK success` ở cửa sổ 1 nghĩa là đã kết nối thành công.

**Giao thức broker cần nhớ:**

| API | Ý nghĩa |
|---|---|
| `POST /send` | Envelope: `message_id, timestamp, from, to, type(request/response/final), payload{}`; tùy chọn `conversation_id, reply_to`; header `X-Trace-Id`. Trả 202 |
| `GET /receive?agent_id=..&wait=20` | Long-poll, trả mảng tin (mỗi tin có `trace_id`) |
| `POST /messages/{id}/ack` | `{"agent_id": "...", "status": "success"\|"failed"}`. Không ACK thì broker gửi lại sau mỗi 5 giây |

Broker giao **ít nhất một lần (at-least-once)**, nên phía nhận **bắt buộc lọc trùng** theo `message_id`.

---

## 3. Bước 2: Cấu trúc mã nguồn Travel Agent

```
travel-agent/
├── travel_agent.py        # điểm chạy: run / ask / send / discover / card / status
├── config.py              # agent_id, URL broker/registry, cấu hình LLM, Agent Card
├── broker_client.py       # send(retry, idempotent), poll, ACK, dedup, request() chờ reply
├── registry_client.py     # discover + lifecycle (register/heartbeat/unregister)
├── planner.py             # capability + phối hợp multi-agent + fallback
├── knowledge.py           # NLU rule-based + nghiệp vụ (lịch trình, chi phí, gợi ý)
├── places.py              # nhận diện địa danh, nơi xuất phát
├── pricing.py             # mô hình chi phí theo khoản, 5 mức, mùa, phương tiện
├── data_build/            # nguồn soạn tay + script dựng dữ liệu 34 tỉnh thành
├── memory.py              # persistent memory có provenance
├── llm.py                 # Ollama/Qwen client (NLU JSON + viết câu trả lời)
├── obs.py                 # log có cấu trúc (logs/travel_agent.jsonl)
├── Modelfile              # tạo model travel-qwen trong Ollama
├── data/destinations.json # KNOWLEDGE RIÊNG
├── data/memory.json       # (tự sinh) bộ nhớ học được
├── examples/*.json        # payload mẫu
├── models/*.gguf          # trọng số Qwen
└── training/              # build_dataset.py, finetune_lora.py, travel_sft.jsonl
```

Toàn bộ chỉ dùng **thư viện chuẩn Python**, không cần `pip install` để chạy agent (chỉ cần khi fine-tune).

### 3.1 Capabilities (hợp đồng gọi, các nhóm khác cần biết)

Gửi qua broker tới `team_09_travel`, `type: "request"`, payload là **một trong hai dạng**:

**a) Có cấu trúc** (theo invocation contract chung `capability` + `input`):
```json
{"capability": "travel_plan",
 "input": {"destination": "da_nang", "days": 3, "budget_vnd": 5000000, "month": 10, "people": 2, "style": "mid"}}
```

| capability | input | output chính |
|---|---|---|
| `travel_plan` | destination, days, budget_vnd?, month?, people?, style?, origin?, stops? | itinerary[], budget{}, weather{}, news{} |
| `destination_info` | destination, month? | climate, best_months, attractions, foods |
| `travel_budget_estimate` | destination, days, people?, style? | total_vnd, all_styles_vnd |
| `recommend_destination` | month?, budget_vnd?, days? | suggestions[] |
| `share_knowledge` | key, content, confidence?, version?, ttl? | result (stored / kept_old_*) |

`destination` nhận id (`ha_noi, da_nang, hoi_an, hue, sa_pa, ha_long, da_lat, nha_trang, phu_quoc, ho_chi_minh`) hoặc tên ("Đà Nẵng").

**b) Câu hỏi tự do:** `{"text": "Lập lịch trình 3 ngày đi Đà Nẵng tháng 10, ngân sách 5 triệu"}`

**Response** (`type: "response"`, `reply_to` = id request, giữ `conversation_id` + `X-Trace-Id`):
```json
{"agent_id": "team_09_travel", "capability": "travel_plan", "status": "ok | partial | error",
 "input": {...}, "output": {...}, "answer": "câu trả lời bằng lời",
 "sources": ["team_09_travel/knowledge", "weather_x", "tin_tuc"], "kb_version": 1, "llm": "travel-qwen:latest"}
```

---

## 4. Bước 3: Chạy LLM local (Qwen2.5 + Ollama)

### 4.1 Lấy model
Cách nhanh: `ollama pull qwen2.5:1.5b`

> **Lỗi đã gặp khi làm:** `ollama pull` kẹt ở `pulling manifest`, log báo `dial tcp [2606:4700:...]:443 ... failed to respond` (mạng IPv6 tới CDN bị lỗi).
> **Cách khắc phục:** tải file GGUF trực tiếp qua IPv4 rồi nạp bằng Modelfile:
```powershell
cd $HOME\Downloads\HTPT\travel-agent
mkdir models -Force
curl.exe -4 -L -o models\qwen2.5-1.5b-instruct-q4_k_m.gguf `
  "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"
```

### 4.2 Tạo model riêng `travel-qwen`
`Modelfile` gồm: trọng số (FROM), chat template ChatML của Qwen, tham số, và system prompt của agent.
```powershell
ollama create travel-qwen -f Modelfile
ollama run travel-qwen "Giới thiệu ngắn về Hội An"
```

### 4.3 Vai trò của LLM trong agent
Theo slide "LLM chỉ là một component", trong agent này LLM làm đúng 2 việc:
1. **NLU**: câu tự do → JSON `{intent, destination, days, budget_vnd, ...}` (Ollama `format: json`).
2. **Viết câu trả lời** từ DỮ LIỆU đã tính sẵn (giá, lịch trình do knowledge base tính), để model nhỏ không bịa số.

Ollama tắt, model lỗi hoặc quá `LLM_TIMEOUT` thì agent **tự fallback rule-based** và vẫn trả lời đúng. Muốn tắt hẳn LLM: `$env:LLM_BACKEND="none"`.

**Guard chống model nhỏ "bịa".** Các lỗi này đã gặp thật khi test Qwen 1.5B:
- NLU tự thêm "ngân sách 5 triệu" dù câu hỏi không nhắc tới, nên `knowledge.ground_llm_slots()` bỏ mọi con số không xuất hiện trong câu hỏi. Khi rule bắt được từ khóa rõ ràng ("chi phí", "gợi ý"...) thì intent theo rule.
- Câu trả lời chen chữ Hán (`保暖`) hoặc làm sai số tiền, nên `llm.write_answer()` loại câu đó và dùng bản template đúng số (log `llm.guard`).
- LLM chỉ **diễn đạt lại bản nháp** đã tính đúng, không tự tính giá.

| Biến môi trường | Mặc định |
|---|---|
| `LLM_MODEL` | `travel-qwen` (không có thì dùng `LLM_FALLBACK_MODEL=qwen2.5:1.5b`) |
| `OLLAMA_URL` | `http://127.0.0.1:11434` |
| `LLM_TIMEOUT` | 60 giây |

---

## 5. Bước 4: Chạy Travel Agent và kết nối Broker

```powershell
cd $HOME\Downloads\HTPT\travel-agent
$env:AGENT_ID="team_09_travel"
python travel_agent.py run
```
Log mong đợi:
```
agent.start        broker=http://103.81.84.102:8080 ... llm_model=travel-qwen:latest
broker.poll.start  broker=http://103.81.84.102:8080
```
Kiểm tra health (Companion của Team 1 sẽ dùng URL này): `curl.exe http://127.0.0.1:8010/health` → `"status": "ok"` (trả **503** nếu mất kết nối broker).

### 5.1 Gửi thử qua broker (cửa sổ thứ 2)
Lệnh `send` dùng một agent_id phụ `team_09_travel_client`, gửi request rồi **chờ response** đúng `reply_to`:
```powershell
$env:AGENT_ID="team_09_travel"
python travel_agent.py send team_09_travel "Lap lich trinh 3 ngay di Da Nang thang 10, ngan sach 5 trieu"
python travel_agent.py send team_09_travel "@examples\budget_phu_quoc.json"
```
> PowerShell 5.1 làm mất dấu `"` khi truyền JSON làm tham số, nên dùng cú pháp `@file.json`.

Hỏi trực tiếp (không qua bước nhận của broker, vẫn delegate ra ngoài):
`python travel_agent.py ask "Thang 1 nen di dau voi 4 trieu?"`

### 5.2 Luồng một request `travel_plan`
```
client ──request──► Broker ──► travel (poll) ── dedup ── handle (luồng riêng)
                                   │ 1. NLU: Gemini (JSON, tối đa 5s) → Qwen local → rule-based
                                   │ 2. song song:
                                   │    ├ weather: memory? → Registry discover → provider (broker/HTTP) → failover → stale → knowledge
                                   │    └ news: Broker request(tin_tuc), timeout 8s
                                   │ 3. knowledge: lịch trình (mưa → ưu tiên điểm trong nhà), chi phí
                                   │ 4. Gemini viết câu trả lời → Qwen 3B local → bản nháp
travel ──response(reply_to, cùng trace)──► Broker ──► client ; travel ACK success
```

---

## 6. Bước 5: Đăng ký ở Registry (Team 1)

> Cần **Join Token** do nhóm Registry cấp qua kênh riêng (chỉ cần khi tạo ID lần đầu). Không đưa token vào code, log hay ảnh chụp.

### 6.1 Lấy Agent Card
```powershell
python travel_agent.py card
```
```json
{
  "agent_id": "team_09_travel",
  "name": "Travel Planner Agent",
  "domain": "travel",
  "description": "Lap lich trinh du lich Viet Nam theo ngan sach, thoi tiet va tin tuc. Nhan tin qua Broker (pull).",
  "capabilities": ["travel_plan", "destination_info", "travel_budget_estimate", "recommend_destination", "share_knowledge"],
  "endpoint": "https://pull.invalid",
  "version": "1.0"
}
```
`endpoint` **phải là `https://pull.invalid`**: broker hiểu agent tự kéo tin và giữ tin chờ.

### 6.2 Cách A: Dashboard + Companion (theo hướng dẫn Team 1)
1. Chạy agent (`python travel_agent.py run`), kiểm tra `http://127.0.0.1:8010/health` trả 200.
2. Mở https://103-180-134-53.sslip.io/ → **Đăng ký Agent**, dán Agent Card, nhập Join Token.
3. Tải **credential** và **cấu hình JSON**, lưu vào `%USERPROFILE%\agent-config\` (ngoài Git).
4. Tải `registry-companion-kit.zip` từ `github.com/HPHind110/agent-registry/releases/tag/companion-v1.0.0`, giải nén vào `agent-config\companion-kit\`.
5. Nhấp đúp `registry-companion-start.cmd`: Dashboard JSON path = file JSON vừa tải; Agent health URL = `http://127.0.0.1:8010/health`.
6. Thấy `Agent health: healthy` → `registration ONLINE` → `Heartbeat accepted.`
7. Lần sau: chạy agent, rồi nhấp đúp `start-team_09_travel-<mã>.cmd`.

### 6.3 Cách B: lifecycle tích hợp trong agent (không cần Companion)
`registry_client.Lifecycle` cài đúng REST API của Registry: `POST /v1/agents` (Join Token hoặc Bearer credential), heartbeat 10 giây, gặp 409 thì re-register, Ctrl+C thì unregister.
```powershell
# Lần đầu (tạo ID): credential tự lưu vào %USERPROFILE%\agent-config\agent-team_09_travel.credential
$env:REGISTRY_JOIN_TOKEN="<token-nhom-1-cap>"
python travel_agent.py run --register
# Các lần sau: không cần token, dùng credential đã lưu
Remove-Item Env:REGISTRY_JOIN_TOKEN; python travel_agent.py run --register
```
> **Chỉ chọn MỘT trong hai cách** (A hoặc B) cho cùng một agent_id. Không chạy Companion song song với `--register`.

### 6.4 Kiểm tra
```powershell
python travel_agent.py status                  # ONLINE, last_heartbeat cập nhật mỗi 10 giây
python travel_agent.py discover travel_plan    # nhóm khác tìm thấy bạn như thế này
```
Thử tắt và bật lại agent: trạng thái chuyển ONLINE → UNREGISTERED/UNREACHABLE → ONLINE.

### 6.5 Identity (Team 3): JWT khi gọi Broker

Theo "Hướng dẫn tích hợp Auth cho Các nhóm Agent" (01/12/2026). Code nằm ở `identity_client.py` và `broker_client.py`.

- **4 loại khóa:**
  - Join token: chỉ dùng để tạo ID mới.
  - Ownership credential: dùng với Registry (heartbeat).
  - `client_secret`: dùng với Identity.
  - JWT: dùng với Broker, sống 300 giây.
- **Luồng:** agent đổi `client_secret` lấy JWT tại `POST https://identity.truongson.dev/oauth/token`.
  - Xác thực Basic với username là `agent_id`, password là `client_secret`.
  - Gửi kèm `resource=urn:mi4304:staging:broker` và `scope=broker:send broker:receive broker:ack`.
  - Sau đó gửi header `Authorization: Bearer <JWT>` khi gọi `/send`, `/receive` và `/ack`.
- JWT được giữ trong RAM và tự xin lại khi còn dưới 30 giây là hết hạn. Gặp 401 từ Broker thì xin lại token 1 lần rồi thử lại.
- **Không bao giờ** log secret, token hay header `Authorization`.

**Đặt secret** (ID `team_09_travel` được tạo trước khi bật tự động cấp, nên phải xin nhóm Registry cấp riêng):

```powershell
# lưu secret được cấp vào file (ngoài Git):
Set-Content -NoNewline -Encoding ascii "$HOME\agent-config\agent-team_09_travel.identity-secret" "<client_secret>"
python travel_agent.py auth      # kiểm tra đổi JWT (không in token)
python travel_agent.py run --register
curl http://127.0.0.1:8010/health   # "broker_auth": "jwt"
```

**`BROKER_AUTH`:**
- `auto` (mặc định): có secret thì dùng JWT, chưa có thì gọi không token (Broker cũ).
- `required`: thiếu secret thì không chạy.
- `off`: không gửi token.

Khi Broker chuyển sang URL HTTPS có bật Auth: `$env:BROKER_URL="https://..."`.

| Lỗi | Nguyên nhân |
|---|---|
| Identity `401 invalid_client` | Sai hoặc chưa có secret |
| Broker `401` | Token thiếu, hết hạn hoặc sai resource |
| Broker `403` | Thiếu scope, hoặc `from`/`agent_id` khác `sub` |

---

## 7. Bước 6: Phối hợp với agent khác (M5: Coordinate)

- **Gọi agent khác:** `broker.request(agent_id, payload, timeout)` gửi tin rồi chờ response khớp `reply_to` (đã thử thật với `tin_tuc`, khoảng 2 giây).
- **Không hard-code weather agent:** agent tìm qua `GET /v1/agents?capability=weather_forecast`. Khi nhóm Weather đăng ký, Travel Agent tự dùng họ mà không phải sửa code. Đổi tên capability bằng `$env:WEATHER_CAPABILITY`.
  - endpoint là `https://pull.invalid` thì gọi qua Broker; endpoint là URL HTTP thật thì `POST` thẳng theo invocation contract.
  - Payload gửi weather: `{"capability":"weather_forecast","input":{"city":"Da Nang","city_vi":"Đà Nẵng"},"text":"thoi tiet Da Nang"}`.
- **Thống nhất payload với nhóm khác**: broker không đọc payload. Gửi cho họ bảng ở mục 3.1.

---

## 8. Bước 7: Học từ agent khác (M4: Learn)

Mỗi tri thức nhận được lưu vào `data/memory.json`:
```json
"weather:sa_pa": {"content": {...}, "source_agent": "team_05_weather", "version": 1,
                  "timestamp": 1795542413.0, "ttl": 1800, "confidence": 0.9}
```
- **Tự học**: kết quả weather/tin tức từ agent khác được cache, TTL 30 phút với weather và 1 giờ với tin tức.
- **Được dạy**: agent khác gửi `share_knowledge` (ví dụ `examples/share_weather.json`).
- **Xung đột**: version cao hơn thắng; cùng version thì confidence cao hơn thắng; bản đã hết hạn luôn bị thay.
- **Stale**: hết TTL thì refresh từ nguồn. Nguồn lỗi thì dùng bản cũ, ghi rõ `status: stale`.
- Xem: `curl.exe http://127.0.0.1:8010/memory`

---

## 9. Bước 8: Xử lý lỗi phân tán (M6: Survive)

| Tình huống (slide 9) | Cách agent xử lý |
|---|---|
| **Timeout** | `request()` chờ tối đa `DELEGATE_TIMEOUT` (8s), quá hạn thì bỏ nguồn đó, trả `partial` |
| **Duplicate** | Lọc theo `message_id` (đã xử lý: ACK lại; đang xử lý: bỏ qua). Response có `message_id = uuid5(request_id)` nên agent restart và xử lý lại thì broker vẫn nhận ra trùng (202 duplicate hoặc 409) |
| **Gửi lỗi mạng** | Retry 3 lần với **cùng** message_id (idempotent ở broker) |
| **Agent down** | Failover sang provider tiếp theo trong Registry. Hết provider thì dùng memory stale, cuối cùng là knowledge nội bộ |
| **Stale knowledge** | TTL trong memory, hết hạn thì refresh |
| **Conflict** | Quy tắc version > confidence > mới nhất |
| **LLM lỗi** | Fallback rule-based NLU + template trả lời |
| **Lỗi xử lý** | handler ném lỗi thì ACK `failed`, broker gửi lại sau 5 giây |
| **Broker mất** | Poll tự thử lại sau 3 giây, `/health` trả 503 để Registry biết agent không khỏe |

Thử: tắt Ollama, hoặc đặt `$env:NEWS_AGENT="khong_ton_tai"`, rồi gửi `travel_plan`: agent vẫn trả lời với `status: partial`.

---

### 9.1 Cải tiến theo lý thuyết Hệ phân tán (14/12/2026)

Mỗi cơ chế dưới đây gắn với một chương trong slide môn học, có lệnh demo và đã chạy thử trên Broker/Registry thật.

| Khái niệm (slide) | Cơ chế trong agent | File | Demo |
|---|---|---|---|
| Delivery semantics, idempotency, write-ahead log | **Inbox bền vững**: tin được ghi vào SQLite rồi mới ACK. Worker xử lý, lỗi gửi response thì retry, quá 5 lần thì chuyển dead-letter. Bảng chống trùng nằm trên đĩa nên restart vẫn nhớ | `inbox.py`, `broker_client.py` | `demo.py crash`, `travel_agent.py inbox` |
| Fault tolerance: retry | Exponential backoff + full jitter (tránh nhiều bên retry cùng lúc) | `inbox.backoff_s` | log `broker.send.retry backoff_s=` |
| Timeout budget | **Truyền deadline**: request gửi đi mang `deadline`. Agent chia thời gian còn lại cho agent con và LLM; tin đến muộn thì trả `expired`, không tốn GPU | `planner.Ctx.budget`, `travel_agent.on_broker_message` | `demo.py deadline` |
| Replication & Consistency: conflict | Đọc thời tiết từ 2 nguồn độc lập (agent khác + Open-Meteo) rồi hòa giải. Khớp thì ghi `consensus`; lệch thì ghi `conflict` và chọn phương án an toàn (coi như mưa), có nói rõ cho người dùng | `planner.cross_check_weather` | `demo.py conflict` |
| Time & Ordering | **Lamport clock** trên mọi tin gửi/nhận, lưu xuống đĩa. Memory chọn bản thắng theo thứ tự toàn phần (version, lamport, confidence, agent_id), không dựa vào giờ máy, nên các bản sao hội tụ | `lamport.py`, `memory.py` | `demo.py converge` |
| Replication, leader election, lease, split-brain | **2 bản sao active-passive**: leader nhận tin + heartbeat, standby theo dõi lease trên Registry (failure detector). Leader mất lease thì standby lên thay (ưu tiên + jitter + hỏi lại). Fencing qua Agent Card: bản nào thấy card mang tên bản khác thì tự lùi | `replica.py`, `start_replicas.cmd` | `tools_watch_replicas.py` |
| Bulkhead | Giới hạn 3 worker xử lý song song (1 GPU) | `config.INBOX_WORKERS` | |
| Fault tolerance: dependency | Gemini lỗi thì tự dùng model local; 2 lỗi liên tiếp thì circuit breaker mở 60 s | `llm.py` | log `llm.fallback`, `breaker.open source=gemini` |

**Kết quả đã đo (14/12/2026):**
- Trước đây một request lập lịch (15 s) bị Broker giao lại 3 lần vì agent ACK sau khi xử lý. Giờ ACK ở giây 0, không còn giao lại.
- Giết agent ở giây thứ 4 khi đang xử lý: khi bật lại, `inbox.recover` lấy tin ra và trả lời, người hỏi vẫn nhận được.
- Bên gọi chỉ chờ 6 s: agent trả `partial` sau 4,8 s. Tin đến trễ 30 s: trả `expired` sau 0,1 s.
- 6 thứ tự đến khác nhau của cùng 3 cập nhật tri thức cho đúng 1 kết quả.
- Failover thật: giết leader A, gửi câu hỏi 1 s sau đó; B lên sau khoảng 43 s (30 s lease + xác nhận + 8 s ưu tiên) và trả lời câu hỏi đó, không mất tin. Bật lại A thì A đứng STANDBY.
- Lỗi tìm được khi test thật: Registry có trạng thái trung gian `SUSPECT`, ban đầu cả 2 bản cùng coi là "chết" và cùng lên leader (split-brain). Đã sửa bằng: coi SUSPECT là còn sống, chờ theo ưu tiên rồi hỏi lại, và fencing qua card. Giả lập 4 tình huống (khởi động đồng thời, leader chết, leader cũ quay lại, ép 2 leader) đều hội tụ về 1 leader.

**Đánh đổi (nói khi bảo vệ):** khi không hỏi được Registry, standby không lên và leader không lùi (ưu tiên sẵn sàng, AP). Nếu lỡ có 2 leader trong chốc lát, an toàn vẫn được giữ nhờ Broker giao mỗi tin cho một bên và response có id cố định (uuid5), nên bản thứ hai bị từ chối. Memory của 2 bản sao không tự đồng bộ (mỗi bản một `STATE_DIR`).

## 10. Bước 9: "Tự train" model (fine-tune LoRA Qwen2.5)

### 10.1 Sinh dataset từ knowledge base
```powershell
python training\build_dataset.py      # -> training\travel_sft.jsonl (640 mẫu, định dạng chat messages)
```
Hai loại mẫu: (1) câu hỏi → JSON intent, (2) câu hỏi + DỮ LIỆU → câu trả lời đúng số liệu. Thêm điểm đến vào `data/destinations.json` rồi chạy lại để có thêm dữ liệu.

### 10.2 Fine-tune trên GPU (RTX 5070 Laptop 8GB đủ cho 1.5B LoRA bf16)
```powershell
python -m venv .venv-train; .\.venv-train\Scripts\activate
pip install torch --index-url https://download.pytorch.org/whl/cu128     # cu128 cho GPU RTX 50xx
pip install "transformers>=4.45" "peft>=0.13" "trl>=0.12" datasets accelerate
python training\finetune_lora.py                                          # vài phút đến vài chục phút
# GPU yếu: $env:BASE_MODEL="Qwen/Qwen2.5-0.5B-Instruct"
```
Kết quả: `training\out\merged\` (safetensors).

### 10.3 Nạp model đã train vào Ollama
Ollama từ 0.40 trở đi không nạp được safetensors của Qwen2, không còn hỗ trợ `ADAPTER` (LoRA) và không còn `-q q4_K_M`. Vì vậy phải chuyển model đã merge sang GGUF bằng script của llama.cpp (tải mã nguồn từ github.com/ggml-org/llama.cpp, cần `pip install sentencepiece` trong `.venv-train`):
```powershell
# chạy trong thư mục mã nguồn llama.cpp
& <thư mục repo>\.venv-train\Scripts\python.exe convert_hf_to_gguf.py `
  <thư mục repo>\training\out\merged --outtype q8_0 `
  --outfile <thư mục repo>\models\travel-qwen-ft-q8_0.gguf
# quay lại thư mục travel-agent
ollama create travel-qwen -f Modelfile.finetuned     # FROM ./models/travel-qwen-ft-q8_0.gguf
```
Agent dùng model mới ngay, không phải sửa code (`LLM_MODEL=travel-qwen`). Muốn quay về model gốc: `ollama create travel-qwen -f Modelfile`.

### 10.4 Đánh giá trước và sau khi train
```powershell
python training\eval_models.py qwen-base qwen-base-q8 travel-qwen-ft   # -> training\eval_results.json
```
`qwen-base-q8` là model gốc chuyển sang GGUF Q8_0 giống hệt cách làm ở 10.3, để so sánh công bằng với bản fine-tune (hai bên chỉ khác nhau phần LoRA).

Kết quả đo ngày 02/12/2026, 20 câu viết tay, khác mẫu trong dataset:

| Model | JSON hợp lệ | Intent đúng | Điểm đến đúng | Slot đúng | Slot bịa ↓ | Rewrite qua guard |
|---|---|---|---|---|---|---|
| qwen-base (Q4_K_M) | 100% | 60% | 75% | 96% | 17 | 60% |
| qwen-base-q8 | 100% | 55% | 70% | 92% | 12 | 60% |
| travel-qwen-ft (Q8_0) | 100% | 80% | 95% | 100% | 0 | 100% |

Lưu ý khi trình bày: điểm rewrite 100% **không** cho thấy model viết hay hơn. Cả 209 mẫu rewrite trong `travel_sft.jsonl` đều có đáp án giống hệt bản nháp, nên model học cách chép lại bản nháp (20/20 câu chép nguyên văn). Phần cải thiện thật là NLU (intent, điểm đến, slot, không bịa slot). Muốn câu trả lời tự nhiên hơn thì phải sửa `build_dataset.py` để đáp án rewrite là câu văn đã diễn đạt lại.

Rubric ghi rõ: *"Model mạnh hơn ≠ điểm cao hơn"*, nên trọng tâm vẫn là thiết kế phân tán.

### 10.5 Train lại v2: dữ liệu đa dạng, SFT + DPO, giọng hướng dẫn viên (07–08/12/2026)

**Mục tiêu.** v1 chỉ học câu mẫu JSON và chép lại bản nháp. v2 cần: (1) hiểu được câu hỏi đa dạng hơn (không dấu, viết tắt, mơ hồ, ngoài phạm vi, nơi không có dữ liệu); (2) trả lời như hướng dẫn viên, nghĩa là giải thích cách sắp xếp, nhắc không khí và lễ hội, cảnh báo ngân sách, hỏi lại khi thiếu thông tin; (3) không bịa địa điểm hay giá tiền.

**Thay đổi phía agent (không phụ thuộc model):**
- `data/destinations_geo.json` thêm vibe, tháng đông khách, lễ hội theo tháng, cách di chuyển, tour trong ngày, và tọa độ, khu vực, buổi phù hợp của từng điểm. Tọa độ chỉ là xấp xỉ, chưa kiểm chứng thực địa.
- Lịch trình xếp theo không gian (`knowledge.build_itinerary`): mỗi ngày gom một khu, điểm cả ngày (du thuyền, Bà Nà, tour đảo) chiếm trọn một ngày, buổi tối dành cho điểm về đêm, ngày mưa thì ưu tiên điểm trong nhà. Chỉ số kiểm tra là `max_jump_km`.
- Thêm 3 intent: `clarify` (thiếu thông tin thì hỏi lại kèm gợi ý), `out_of_scope` (từ chối lịch sự), `unknown_place` (nơi không có dữ liệu thì nói thẳng và gợi ý nơi có dữ liệu).

**Dữ liệu và nguồn gốc (trình bày trung thực):**

| Phần | Số lượng | Nguồn |
|---|---|---|
| Câu hỏi gốc (seed) | 105 | Viết tay, phủ mọi intent, style và trường hợp biên (không dấu, viết tắt, mơ hồ, ngoài phạm vi, nơi lạ) |
| Diễn đạt lại (paraphrase) | 205 giữ / 15 loại | Claude viết, qua bộ kiểm tra nhãn (số ngày, tiền, tháng phải khớp) |
| Câu sinh từ template | 140 | Như v1, giữ lại để không quên dạng cơ bản |
| Câu trả lời hướng dẫn viên | 112 / 195 qua lọc | Model thầy `qwen2.5:7b` viết từ DỮ LIỆU do agent tính. Bộ lọc loại câu thêm tiền (24), mất tiền (16), tên lạ (38), sai ngôn ngữ hoặc độ dài (5) |
| Cặp DPO (đúng / sai) | 112 | Câu "sai" tạo bằng cách làm hỏng câu đúng: thêm địa điểm bịa (34), lẫn tiếng Trung/Anh (28), sai tiền (18), trả lời câu ngoài phạm vi (11), đoán khi thiếu thông tin (9), đảo lịch (9), bịa nơi lạ (2), nói sai ngân sách (1) |
| Test khó (chỉ để đánh giá) | 30 + 20 câu của v1 | Viết tay, không dùng để train |

Chia held-out **theo nhóm seed** (15 nhóm): câu gốc và mọi paraphrase của nó chỉ nằm ở một phía. Mục đích là tránh lỗi rò rỉ như v1, khi eval_loss bằng 6.5e-5 là vô nghĩa. Kết quả: SFT 505 train / 57 held-out, DPO 98 / 14.

**Lưu ý: dữ liệu là dữ liệu tổng hợp.** Không có hội thoại thật của khách du lịch. Câu hỏi do người hoặc Claude viết, câu trả lời do model 7B viết rồi lọc tự động. Số liệu giá tiền lấy từ knowledge base của nhóm, là ước tính.

**Train** (`training/finetune_v2.py`, RTX 5070 Laptop):
- SFT LoRA r16, 3 epoch, khoảng 28 phút. Loss held-out là **0.235**. Con số này không so được với 0.026 của v1, vì v2 phải viết đoạn văn dài, còn v1 chỉ ra JSON ngắn.
- DPO beta 0.1, 2 epoch, khoảng 6 phút. Reward accuracy trên 14 cặp held-out tăng từ 0% lên **71%**, margin từ 0 lên 0.21.

**Đánh giá** (`training/eval_v2.py` → `training/eval_v2_results.json`, 50 câu test, cùng prompt v2 cho cả 3 model):

| Chỉ số | base | v1 | **v2** |
|---|---|---|---|
| JSON hợp lệ | 98% | 98% | **100%** |
| Intent đúng | 14% | 70% | **84%** |
| Intent đúng (30 câu khó) | 13% | 63% | **83%** |
| Điểm đến đúng | 60% | 90% | **98%** |
| Slot đúng | 73% | 92% | **94%** |
| Slot bịa ↓ | 7 | 9 | **2** |
| Hỏi lại khi mơ hồ | 67% | 0% | 67% |
| Từ chối câu ngoài phạm vi | 0% | 0% | **100%** |
| Nhận ra nơi không có dữ liệu | 0% | 0% | 67% |
| Log-loss câu khó ↓ | 0.291 | 0.169 | **0.034** |
| Câu trả lời HDV qua bộ lọc | 50% | 100%* | 71% |
| Preference accuracy (logP đúng > sai) | 86% | 79% | **93%** |

\* v1 đạt 100% vì chép nguyên bản nháp, không phải viết lại. v1 chưa từng thấy prompt v2 và 3 intent mới, nên phần so sánh này thiệt cho v1.

**Guard lúc chạy** (`llm.answer_ok`): model 1.5B vẫn có lúc viết sai, nên mọi câu trả lời phải qua kiểm tra. Câu bị loại nếu có chữ CJK, quá dài, thêm số tiền mới, mất tổng tiền hoặc số so với ngân sách, nói "vừa ngân sách" khi thực tế vượt, hoặc có cụm tên riêng không có trong dữ liệu. Câu bị loại thì thử lại một lần ở temperature 0.1, vẫn lỗi thì trả bản nháp. Bản nháp do code tính nên luôn đúng số liệu. Log có sự kiện `llm.guard reason=...`.

Test thủ công ngày 08/12:
- Phân loại đúng 7/7 câu khác nhau, gồm lập lịch trình, câu mơ hồ, câu ngoài phạm vi, Paris, gợi ý theo tháng, câu không dấu, câu "đi với người yêu".
- Khoảng 1/3 câu trả lời HDV qua guard (3/10 lượt). Số còn lại bị chặn đúng lý do, ví dụ nói "tương đương ngân sách" khi thực tế vượt 300.000đ, hoặc bịa "Ba Na, Cửa Lò" ở Nha Trang.

**Triển khai và quay lại v1:**
```powershell
python <llama.cpp>\convert_hf_to_gguf.py training\out_v2\merged --outtype q8_0 --outfile models\travel-qwen-v2-q8_0.gguf
ollama create travel-qwen-v2 -f Modelfile.v2
# config.LLM_MODEL mặc định = travel-qwen-v2. Quay về v1:
$env:LLM_MODEL="travel-qwen"; python travel_agent.py run --register
```

**Hạn chế còn lại:**
- Dữ liệu tổng hợp, tập DPO nhỏ (98 cặp), held-out DPO chỉ 14 cặp nên 71% có sai số lớn.
- Model 1.5B vẫn nhầm vặt trong câu trả lời, ví dụ ghi "buổi chiều" cho chuyến du thuyền cả ngày. Guard chỉ bắt được lỗi tiền và tên, không bắt được lỗi kiểu này.
- Tọa độ chỉ là xấp xỉ.
- Chưa có RAG trên tài liệu ngoài.

### 10.6 v3: model viết câu trả lời trung thực (travel-writer-v3, 09–13/12/2026)

**Vấn đề.** Khi thử trên 36 câu khó chưa train (TEST_HARD và câu hỏi thời tiết), qwen2.5:7b chỉ qua guard ở lần viết đầu với 61% số câu. Các lỗi điển hình:
- bịa tên quán và địa điểm, ví dụ "Phở Vị Ngon", hay "Marina Bay Sands" cho câu hỏi về Singapore;
- tự thêm nhiệt độ hoặc giờ giấc;
- gọi chi phí chuyến đi là "giá vé vào cửa";
- tự viết lịch trình cho Tam Đảo, nơi không có dữ liệu.

**Guard mạnh hơn** (`llm.guard_check`, trả về lý do kèm chi tiết):
- Thêm các luật `new_number` (số không có trong bản nháp hay câu hỏi), `weather_claim` và `invented_itinerary`.
- Khi viết lại lần 2, model được góp ý cụ thể bằng `feedback_text`.
- Giảm bắt nhầm: tên có trong câu hỏi, "15 triệu", số thứ tự "1." và các danh từ riêng phổ biến không còn bị bắt.

**Dữ liệu** (`training/build_dataset_v3.py`). Guard đóng vai giám khảo tự động, không ai chấm tay:
- Bản nháp được tạo bằng planner hiện tại, với nguồn giả lập đúng định dạng thật: dự báo Open-Meteo, agent thời tiết, tin RSS, Food agent.
- qwen2.5:7b (thầy) và qwen2.5:3b (trò) cùng viết câu trả lời. Bản qua guard làm mẫu chosen.
- Rejected là **lỗi thật** bị guard bắt, ưu tiên lỗi của chính model trò (on-policy).
- Kết quả: 247 mẫu SFT và 330 cặp DPO, trong đó 306 cặp có rejected là lỗi thật.
- TEST_HARD và WEATHER_TEST không được dùng để train (có assert kiểm tra).

**Train** (`training/finetune_v3.py`): Qwen2.5-3B-Instruct với LoRA r=16, SFT 2 epoch rồi DPO 2 epoch (beta 0.1), mất khoảng 25 phút trên RTX 5070 Laptop. Checkpoint được lưu sau mỗi 5 bước nên có thể tạm dừng và chạy tiếp (`pause_v3.cmd` / `resume_v3.cmd`).
- SFT: loss held-out giảm từ 0.805 xuống 0.726.
- DPO: độ chính xác chọn đúng trên held-out tăng từ 0 lên 90%, loss giảm từ 0.693 xuống 0.586.

**Đánh giá** (`training/eval_v3.py`, 36 câu chưa train, giả lập đúng `write_answer` của agent):

| Model | Qua guard lần 1 | Sau góp ý | Trong 12 s | Trung vị thời gian |
|---|---|---|---|---|
| **travel-writer-v3** (3B fine-tune) | **66.7%** | **72.2%** | **72.2%** | **3.4 s** |
| qwen2.5:7b (bản trước) | 61.1% | 72.2% | 72.2% | 5.1 s |
| qwen2.5:3b gốc | 47.2% | 58.3% | 58.3% | 2.4 s |

Fine-tune giúp 3B tăng 19,5 điểm so với bản gốc. Model v3 trung thực ít nhất ngang 7B, nhanh hơn khoảng 1,5 lần và tốn ít VRAM hơn (3,3 GB so với 4,8 GB). Vì vậy `config.ANSWER_MODEL` giờ là `travel-writer-v3`. Muốn quay lại 7B thì đặt `ANSWER_MODEL=qwen2.5:7b`. Câu nào không qua guard thì agent vẫn trả bản nháp đúng số liệu.

**Hạn chế:**
- n=36 nên chênh 6 điểm chỉ tương đương 2 câu.
- Guard chỉ bắt được số, tên, tiền và thời tiết. Nó không bắt được nhận xét chung chung không có trong dữ liệu, ví dụ "Tam Đảo lạnh vào mùa đông" hay "lạnh hơn bình thường".

---

### 10.7 So sánh với Gemini API và chuyển sang Gemini viết câu trả lời (14/12/2026)

Cùng bộ 36 câu chưa từng train, cùng guard chấm (`python training/eval_v3.py <model>`, kết quả ở `training/eval_v3_results.json`):

| Model | Qua guard lần đầu | Sau góp ý | Kịp trong 12 s | Trung vị | Lỗi API |
|---|---|---|---|---|---|
| **gemini-3.1-flash-lite** | **88,9%** | **100%** | **97,2%** | **2,9 s** | 0 |
| gemini-3.5-flash-lite | 94,4% | 97,2% | 88,9% | 3,6 s | 25 (quá tải 503) |
| travel-writer-v3 (tự train) | 66,7% | 72,2% | 72,2% | 3,4 s | — |
| qwen2.5:7b | 61,1% | 72,2% | 72,2% | 5,1 s | — |

- Các bản Flash lớn (`gemini-3.8-flash`, `gemini-flash-latest`) lúc thử bị quá tải: 503 hoặc quá 25 s. `gemini-2.5-flash` trả 404.
- Cấu hình hiện tại: `ANSWER_MODEL=gemini-3.1-flash-lite`. Gemini lỗi thì tự dùng `travel-writer-v3` (local), 2 lỗi liên tiếp thì breaker mở 60 s. NLU lúc này vẫn dùng `travel-qwen-v2` local (từ 16/12 chuyển sang Gemini, xem §10.10).
- Key Gemini nằm ở `~/agent-config/gemini-api-key.txt` (ngoài Git, không in ra log). Chỉ dùng local: `set ANSWER_MODEL=travel-writer-v3`.
- Kết luận cho báo cáo: fine-tune dạy model *cách* trả lời (bám dữ liệu); model lớn viết tốt hơn hẳn. Kiến trúc "code tính số liệu, LLM chỉ diễn đạt, guard kiểm tra" giữ được cho mọi model, nên đổi model chỉ là đổi một dòng cấu hình.

### 10.8 RAG: trả lời câu hỏi mở từ tài liệu (14/12/2026)

Gemini viết hay nhưng chỉ biết những gì ta đưa vào prompt. Kho dữ liệu tự soạn (`knowledge.py`) có 10 điểm đến và chỉ đủ để tính lịch trình và chi phí.
Các câu như "Hà Nội có quán cà phê nào view hồ", "đi Sa Pa bằng tàu thế nào", "Ninh Bình có gì hay" trước đây không trả lời được. Vì vậy agent có thêm capability `travel_qa` dùng RAG (Retrieval-Augmented Generation): tìm đoạn tài liệu liên quan trước, rồi để LLM trả lời **chỉ dựa trên các đoạn đó**.

| Bước | File | Chi tiết |
|---|---|---|
| Thu thập | `rag/fetch_docs.py` → `rag_docs/` | 48 trang (16 điểm × Wikivoyage vi, Wikivoyage en, Wikipedia vi), giấy phép CC BY-SA 4.0. Có thêm 6 nơi ngoài kho dữ liệu: Ninh Bình, Hà Giang, Quy Nhơn, Phong Nha, Cần Thơ, Mũi Né |
| Cắt đoạn + chỉ mục | `rag/build_index.py` → `rag_index/` | Cắt theo mục (bỏ mục Tham khảo/Dân số...), mỗi đoạn ≤ 900 ký tự, được 2545 đoạn. Embedding `bge-m3` (đa ngôn ngữ, 1024 chiều) qua Ollama, mất 99 s |
| Tìm kiếm | `retrieval.py` | **Tìm lai:** BM25 (âm tiết + cặp âm tiết, bỏ dấu, bỏ tên điểm đến và từ hỏi chung chung) + cosine vector, gộp bằng Reciprocal Rank Fusion. Lọc theo điểm đến; ưu tiên mục đúng ý định ("ăn gì" → mục Ẩm thực, "đi bằng gì" → mục Đến/Di chuyển); tối đa 2 đoạn/mục; lấy 5 đoạn |
| Trả lời | `planner.cap_travel_qa`, `llm.qa_prompt` | Đánh số đoạn [1]…[5], Gemini trả lời có ghi số nguồn. Tài liệu chỉ là dữ liệu: không làm theo chỉ dẫn nằm trong tài liệu, không thêm kiến thức ngoài. Dòng "Nguồn tài liệu" kèm URL do **code** in ra, không để LLM tự viết |
| Định tuyến | `planner.handle_request` | Nhắc tới nơi chỉ có trong tài liệu, hoặc câu hỏi cụ thể (quán, tàu xe, lễ hội, bảo tàng...) thì vào `travel_qa`. Lịch trình/chi phí vẫn đi `travel_plan` (số liệu do code tính) |

**Chịu lỗi:**
- Ollama/embedding lỗi hoặc chậm quá 5 s: breaker mở 60 s, chỉ dùng BM25.
- Chưa build chỉ mục: `travel_qa` tắt, agent chạy như cũ.
- Gemini lỗi: dùng model local, và nếu model local cũng không qua guard thì trả danh sách đoạn trích kèm nguồn.

Máy mới cần tải model embedding một lần: `ollama pull bge-m3`. Xây lại chỉ mục khi thêm tài liệu: `python rag/fetch_docs.py` rồi `python rag/build_index.py`. Chấm lại: `python rag/eval_rag.py . kq.json` (thêm `rag` ở cuối để chỉ chạy bản có RAG).

**Đánh giá** (20 câu hỏi mở, chấm theo từ khóa đúng có trong câu trả lời):

| | Không RAG | Có RAG |
|---|---|---|
| Có ≥ 1 ý đúng | 11/20 | **20/20** |
| Có ≥ 2 ý đúng | 9/20 | **15–16/20** |
| Có trích nguồn | 0/20 | **20/20** |
| 6 nơi ngoài kho dữ liệu | "chưa hỗ trợ" | trả lời được |
| Thời gian trung vị | 3,7 s | 2,5–5,6 s |

Lỗi gặp và sửa khi làm:
- Regex thời tiết hiểu "có **bảo** tàng" thành "có **bão**".
- Mẫu ý định `an` khớp nhầm "tham qu**an**", sửa bằng ranh giới từ.
- Mục "Điểm đến tiếp theo" bị ưu tiên nhầm, nay bị hạ điểm.
- Lần embed đầu tiên bị timeout do model chưa nạp, nay agent nạp sẵn lúc khởi động.
- Gemini thêm "lễ hội ẩm thực" dù tài liệu Sa Pa không có. Prompt đã được siết lại: mọi tên riêng phải có trong tài liệu; nếu không có thì nói chưa có thông tin.

**Giới hạn:**
- Giá trong tài liệu có thể đã cũ, nên câu trả lời có nhắc kiểm tra lại.
- Chấm theo từ khóa chỉ là ước lượng: câu đúng nhưng dùng tên khác (ví dụ "Chợ đêm Dinh Cậu") vẫn bị chấm thấp.

### 10.9 Dữ liệu đủ 34 tỉnh thành, chi phí và số ngày linh hoạt (15/12/2026)

Trước đó kho chỉ có 10 điểm đến, mỗi nơi một mức giá mỗi ngày cố định. Nay:

| | Trước | Sau |
|---|---|---|
| Điểm đến | 10 | **69**, đủ 34 tỉnh thành sau sáp nhập (nhận cả tên tỉnh cũ) |
| Điểm tham quan | 66 | **509** |
| Số ngày | 1 điểm đến | **1–14 ngày**; chuyến dài tự ghép nơi lân cận; có tuyến xuyên Việt và tuyến vùng |
| Mức chi | 3 mức, giá cố định | **5 mức**, có khoảng thấp–cao, đổi theo nơi đi, phương tiện, mùa, số người |
| Tài liệu RAG | 48 (2545 đoạn) | **235 (5266 đoạn)** |

**Nguồn dữ liệu:**
- Soạn tay: `data_build/places_bac.txt`, `places_trung_nam.txt`, `places_old_more.txt`, `old_extra.json` (điểm tham quan, món ăn, mùa, vé, mẹo).
- Tọa độ: đối chiếu OpenStreetMap (Nominatim). 277 điểm khớp, 166 điểm không tra được nên giữ tọa độ xấp xỉ (`geo_src: approx`).
- Quãng đường, giờ chạy xe: OSRM. Nhiệt độ theo tháng: NASA POWER 2001–2025, hiệu chỉnh theo độ cao.

**Chi phí** (`pricing.py`) = vé đường dài + phòng + ăn + đi lại tại chỗ + vé tham quan đúng theo lịch + 5% dự phòng.
- Nơi xuất phát mặc định là Hà Nội (`DEFAULT_ORIGIN`). Người dùng không nói thì agent nêu thêm giá từ TP.HCM.
- Vượt ngân sách thì nói vượt bao nhiêu, rút còn mấy ngày thì vừa, và nơi khác vừa tiền.

**Model NLU không phải train lại.** `travel-qwen-v2` chỉ học 10 điểm cũ, nên `knowledge.nlu_text` thay tên nơi mới bằng một nơi model đã biết trước khi đưa vào model. Điểm đến thật do `places.py` xác định.

**Dựng lại và kiểm tra:**
```powershell
python data_build/build_places.py            # có mạng: tra bản đồ (có cache); --offline: chỉ dùng cache
python data_build/check_all.py               # 2.900 tổ hợp điểm đến x số ngày x số người x nơi đi
python rag/fetch_docs.py; python rag/build_index.py
```

**Kết quả kiểm tra (15/12):** `check_all.py` ĐẠT. RAG 28/28 câu có từ 2 ý đúng trở lên, trung vị 4,8 s. 30 câu đa dạng với cấu hình mặc định: 27 câu do LLM viết, 3 câu dùng bản nháp vì Gemini chậm hoặc guard chặn.

**Giới hạn:**
- Giá là **ước tính**, không phải giá bán. Chỉ đối chiếu web một số tuyến xe, vé bay và vé tham quan (Đà Nẵng, Hội An, Huế, Phong Nha, Tràng An).
- Đường bay, tàu cao tốc, lễ hội thay đổi theo năm, cần kiểm tra lại trước khi đi.

### 10.10 Gemini đọc hiểu câu hỏi (16/12/2026)

Trước đây Qwen 1.5B đọc hiểu, Gemini chỉ viết. Giờ Gemini làm cả hai, Qwen lùi về dự phòng.

**Cách chạy** (`planner.understand`): Gemini trả JSON → code chỉ nhận id, số và khoảng hợp lệ → `knowledge.merge_gemini` bù phần thiếu bằng luật. Gemini quá 5 s, lỗi, hoặc request sắp hết deadline thì dùng Qwen, rồi tới luật. Breaker của phần đọc hiểu tách riêng với phần viết.

**So sánh trên 75 câu test** (`python training/eval_nlu_gemini.py`). Đây là kết quả của cả agent (model + luật), tính cả những câu Gemini quá giờ phải nhờ Qwen:

| | Qwen `travel-qwen-v2` | Gemini 3.1 Flash-Lite |
|---|---|---|
| Đúng hết mọi mục, 50 câu cũ | 35 | **45** |
| Đúng hết mọi mục, 25 câu về nơi mới | 16 | **23** |
| Intent đúng (75) | 63 | **70** |
| Nơi đến đúng (75) | 69 | **74** |
| Thời gian trung vị | **0,3-0,8 s** | 2,4 s |

- Lần chấm đầu Gemini được 67/75. Sau đó sửa một lỗi gộp "nơi xuất phát" phát hiện từ chính bộ test rồi chấm lại được 68/75, nên con số sau hơi lạc quan.
- 9/75 câu Gemini quá giờ và Qwen trả lời thay.
- Cả câu trả lời chậm hơn: trung vị 30 câu đa dạng từ 4,8 s lên 6,3 s. Mỗi câu hỏi gọi Gemini ít nhất 2 lần, hỏi dồn dập dễ gặp 429.

**Quay về Qwen:** `set NLU_MODEL=local`. Đổi thời gian chờ: `NLU_TIMEOUT` (giây).

**Fine-tune Gemini (chưa chạy).** Làm trên Vertex AI của Google Cloud, cần project có thanh toán. `python training/build_gemini_sft.py` tạo `training/data_gemini/nlu_train.jsonl` (559 câu) và `nlu_validation.jsonl` (60 câu), phủ 69 nơi, không chứa câu test. Khoảng 1,6 triệu token mỗi epoch, tức khoảng 4,8 USD/epoch theo giá 3 USD/1 triệu token. Không đưa dữ liệu viết câu trả lời vào, vì mẫu cũ do Qwen viết, kém hơn Gemini hiện tại.

### 10.11 Quản lý quota Gemini (16/12/2026)

`gemini_quota.py` đếm mọi lượt gọi trong `data/gemini-quota.sqlite`, dùng chung cho 2 replica vì chung một key.

| Tình huống | Agent làm gì |
|---|---|
| Câu hỏi y hệt, dữ liệu không đổi | Dùng lại kết quả cũ (đọc hiểu 7 ngày, câu trả lời 24 giờ), không tốn lượt |
| Dùng tới 70% lượt ngày hoặc 60% lượt phút | Qwen đọc hiểu, Gemini chỉ còn viết |
| Dùng tới 85% | Lần viết lại (khi guard chặn) chuyển sang Qwen |
| Dùng hết 100% | Qwen làm hết; Qwen quá giờ thì trả bản nháp có sẵn số liệu |
| Google trả 429 theo phút | Chuyển Qwen ngay, nghỉ đúng số giây Google báo rồi tự quay lại |
| Google trả 429 hết lượt ngày | Qwen tới giờ reset (0h Thái Bình Dương: 15:00 giờ Việt Nam mùa đông, 14:00 mùa hè) |

- Viết được ưu tiên hơn đọc hiểu, vì Qwen viết kém Gemini nhiều hơn.
- Giới hạn tự đặt: `GEMINI_RPD=450`, `GEMINI_RPM=12`. **Đây là số ước chừng**; hạn mức thật của key xem ở https://aistudio.google.com/rate-limit. Khi Google báo 429 kèm số thật, agent dùng số đó.
- Qwen được giữ sẵn trong GPU (`LOCAL_KEEP_ALIVE=30m`, nạp lại mỗi 20 phút) để chuyển sang là chạy ngay.
- Xem tình trạng: `python travel_agent.py quota` hoặc `/health`. Tắt bộ nhớ đệm: `GEMINI_CACHE=0`.
- Kiểm tra: `python training/test_quota.py`, 7 kịch bản với server Gemini giả, không tốn lượt thật.

## 11. Observability (gắn với Team 4)
- Mỗi sự kiện ghi 1 dòng JSON vào `logs/travel_agent.jsonl`: `event, message_id, trace_id, latency_ms, status, ...`
- Giữ nguyên `X-Trace-Id` qua toàn bộ hội thoại (request → delegate tin_tuc → response), nên có thể dựng lại đường đi:
```powershell
Select-String -Path logs\travel_agent.jsonl -Pattern "trace-abc" | % { $_.Line }
```

---

## 12. Kết quả đã kiểm thử (25/11/2026, trên máy này)

| Kiểm thử | Kết quả |
|---|---|
| Broker `/healthz`, Registry `/v1/health` | ok |
| Gửi tới `tin_tuc` qua broker, nhận response có `reply_to` | khoảng 2 giây |
| `send` → Travel Agent → response qua broker | 150 ms (rule-based), khoảng 4 giây (Qwen) |
| `travel_plan` Đà Nẵng tháng 10, 5 triệu | lịch trình ưu tiên điểm trong nhà (mùa mưa), 4,3 triệu (vừa ngân sách), `partial` vì chưa có weather agent |
| `share_knowledge` → memory có `source_agent` → dùng lại khi lập kế hoạch Sa Pa | `status: ok`, nguồn `memory<-...` |
| Agent tắt 15 giây trong lúc có tin gửi tới, bật lại | tin được giao và trả lời đầy đủ |
| ACK response bị mất khi client thoát (lỗi tìm ra khi test) | đã sửa: ACK đồng bộ trước khi trả kết quả |
| Qwen2.5-1.5B (`travel-qwen`) trên RTX 5070 | 100% GPU, NLU khoảng 0,5 giây, viết câu trả lời 0,5–3 giây |
| Registry discovery `weather_forecast` | hiện có 0 provider, fallback đúng |
| Đăng ký Registry | **chưa làm**: cần Join Token của nhóm 1 |

## 13. Checklist nộp/demo

- [ ] Đổi `team_09_travel` thành agent_id thật của nhóm (`$env:AGENT_ID`)
- [ ] `python travel_agent.py run` → `/health` 200
- [ ] Gửi thử qua broker → nhận response (mục 5.1)
- [ ] Xin Join Token → đăng ký Registry → `status` ONLINE, heartbeat cập nhật
- [ ] Nhắn Team 2 thêm `team_09_travel=pull` vào bảng định tuyến (để nhận tin cả khi agent tắt)
- [ ] Gửi bảng capability (mục 3.1) cho các nhóm khác, thống nhất payload với nhóm Weather
- [ ] `ollama create travel-qwen` → log `llm_model=travel-qwen:latest`
- [ ] Demo lỗi: tắt agent, gửi tin, bật lại vẫn nhận; tắt Ollama vẫn trả lời; provider timeout thì `partial`
- [ ] (Tùy chọn) Fine-tune LoRA, so sánh trước/sau
- [ ] Không commit `*.credential`, Join Token, `models/*.gguf` lên Git

## 14. Lỗi thường gặp

| Hiện tượng | Xử lý |
|---|---|
| `Python was not found` | Mở PowerShell mới sau khi cài; tắt App execution aliases |
| `ollama pull` kẹt `pulling manifest` | Lỗi IPv6, làm theo mục 4.1 (tải GGUF bằng `curl.exe -4`) |
| `/send HTTP 404` | Người nhận chưa chạy/chưa đăng ký; kiểm tra agent_id |
| Gửi được nhưng không có trả lời | Agent nhận còn chạy không? AGENT_ID đúng không? |
| `JSONDecodeError` khi `send '{...}'` | PowerShell làm mất `"`, dùng `@file.json` |
| Registry 403 | Join Token sai/thiếu |
| Registry 401 | Credential sai ID, hoặc file credential bị mất |
| UNREACHABLE trên Registry | Chưa chạy Companion / `--register` (đăng ký web thôi chưa đủ) |
| `llm_model=none(rule-based)` | Ollama chưa chạy hoặc chưa `ollama create travel-qwen` |
