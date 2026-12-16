"""Cấu hình chung của Travel Agent. Mọi giá trị đều đọc được từ biến môi trường."""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
# Trạng thái runtime (inbox, memory, lamport). Bản sao thứ 2 trên cùng máy: đặt STATE_DIR khác.
STATE_DIR = os.environ.get("STATE_DIR", DATA_DIR)
os.makedirs(STATE_DIR, exist_ok=True)
LOG_DIR = os.path.join(BASE_DIR, "logs")

# ----- Danh tính (Identity) -----
# Mẫu bắt buộc: team_<số nhóm>_<tên>, không dấu, không dấu cách.
AGENT_ID = os.environ.get("AGENT_ID", "nhom_09_travel")  # card tạo lại 14/12/2026 trên Dashboard
AGENT_NAME = os.environ.get("AGENT_NAME", "Travel Planner Agent")
AGENT_VERSION = "1.0"
DOMAIN = "travel"
CAPABILITIES = [
    "travel_plan",            # lập lịch trình N ngày theo ngân sách
    "destination_info",       # thông tin một điểm đến
    "travel_budget_estimate", # ước tính chi phí
    "recommend_destination",  # gợi ý điểm đến theo tháng / ngân sách
    "share_knowledge",        # nhận tri thức do agent khác chia sẻ (persistent memory)
    "travel_qa",              # hỏi đáp mở từ tài liệu du lịch (RAG, có trích nguồn), đủ 34 tỉnh thành
]

# ----- Hạ tầng -----
BROKER_URL = os.environ.get("BROKER_URL", "http://103.81.84.102:8080").rstrip("/")
REGISTRY_URL = os.environ.get("REGISTRY_URL", "https://103-180-134-53.sslip.io").rstrip("/")
# Agent tự kéo tin từ broker => endpoint đăng ký ở Registry là marker này.
PULL_ENDPOINT = "https://pull.invalid"

# ----- Identity (Team 3): đổi client_secret lấy JWT để gọi Broker -----
IDENTITY_URL = os.environ.get("IDENTITY_URL", "https://identity.truongson.dev").rstrip("/")
BROKER_RESOURCE = os.environ.get("BROKER_RESOURCE", "urn:mi4304:staging:broker")
BROKER_SCOPES = ["broker:send", "broker:receive", "broker:ack"]
_CONFIG_DIR = os.path.join(os.path.expanduser("~"), "agent-config")
# File chứa client_secret (tải từ Registry Dashboard / do nhóm Registry cấp). KHÔNG commit.
IDENTITY_SECRET_FILE = os.environ.get(
    "AGENT_SECRET_FILE", os.path.join(_CONFIG_DIR, "agent-%s.identity-secret" % AGENT_ID))
# BROKER_AUTH: auto     -> có secret thì gửi JWT, chưa có thì gọi không token (Broker cũ)
#              required -> bắt buộc có JWT, thiếu secret thì không chạy
#              off      -> không gửi token
BROKER_AUTH = os.environ.get("BROKER_AUTH", "auto")

# ----- HTTP server cục bộ (health check cho Companion + /invoke để test) -----
HTTP_HOST = os.environ.get("HTTP_HOST", "127.0.0.1")
HTTP_PORT = int(os.environ.get("PORT", "8010"))

# ----- Phối hợp với agent khác -----
NEWS_CAPABILITY = os.environ.get("NEWS_CAPABILITY", "news_search")  # tìm agent tin tức qua Registry
NEWS_AGENT = os.environ.get("NEWS_AGENT", "tin_tuc")              # dự phòng khi Registry không có ai
WEATHER_CAPABILITY = os.environ.get("WEATHER_CAPABILITY", "weather_forecast")


def _caps(env, default):
    return [c.strip() for c in os.environ.get(env, default).split(",") if c.strip()]


# Các nhóm đặt tên capability khác nhau -> tìm theo nhiều tên rồi theo domain (danh sách lớp:
# Weather = nhóm 13, News = nhóm 10, Food = nhóm 8, Finance = nhóm 6, Planner = nhóm 4).
WEATHER_CAPABILITIES = _caps("WEATHER_CAPABILITIES", WEATHER_CAPABILITY + ",forecast,weather,get_weather,"
                                                     "weather_current,rainfall_risk")
NEWS_CAPABILITIES = _caps("NEWS_CAPABILITIES", NEWS_CAPABILITY + ",news,search_news,news_analysis,latest_news")
FOOD_CAPABILITIES = _caps("FOOD_CAPABILITIES", "food_recommendation,food,restaurant_search,local_food,recommend_food")
FOOD_TIMEOUT = float(os.environ.get("FOOD_TIMEOUT", "6"))
DELEGATE_TIMEOUT = float(os.environ.get("DELEGATE_TIMEOUT", "8"))  # giây chờ agent khác trả lời
WEATHER_CACHE_TTL = int(os.environ.get("WEATHER_CACHE_TTL", "1800"))  # 30 phút
# Số request xử lý song song (bulkhead: 1 GPU, LLM chạy tuần tự -> nhiều hơn chỉ làm chậm tất cả)
INBOX_WORKERS = int(os.environ.get("INBOX_WORKERS", "3"))
# Chừa lại để gửi response trước deadline của bên gọi (giây)
DEADLINE_RESERVE_S = float(os.environ.get("DEADLINE_RESERVE_S", "1.5"))

# Nơi xuất phát mặc định khi người hỏi không nói (id điểm đến, vd. ha_noi, ho_chi_minh, da_nang)
DEFAULT_ORIGIN = os.environ.get("DEFAULT_ORIGIN", "ha_noi")

# ----- LLM chạy local (Ollama + Qwen) -----
# LLM_BACKEND=ollama  -> gọi Ollama ở OLLAMA_URL
# LLM_BACKEND=none    -> chỉ dùng rule-based (agent vẫn hoạt động đầy đủ)
LLM_BACKEND = os.environ.get("LLM_BACKEND", "ollama")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
# Model mặc định: travel-qwen (tạo từ Modelfile); nếu chưa tạo thì dùng qwen2.5:1.5b
LLM_MODEL = os.environ.get("LLM_MODEL", "travel-qwen-v2")   # rollback v1: LLM_MODEL=travel-qwen
LLM_FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL", "qwen2.5:1.5b")
# Model VIẾT câu trả lời (tư vấn viên): travel-writer-v3 = Qwen2.5-3B fine-tune SFT+DPO chống bịa
# (training/finetune_v3.py). Eval 36 câu chưa train (training/eval_v3_results.json): qua guard lần đầu 67%
# so với 61% của qwen2.5:7b và 47% của 3B gốc; nhanh hơn 7B ~1.5 lần, tốn ít VRAM hơn.
# Quay lại 7B: ANSWER_MODEL=qwen2.5:7b. Không có model này thì tự dùng LLM_MODEL. Tắt: ANSWER_MODEL="".
# 14/12/2026: eval cùng 36 câu (training/eval_v3_results.json): gemini-3.1-flash-lite qua guard lần đầu 88.9%,
# sau góp ý 100%, trung vị 2.9s, 0 lỗi API -> dùng làm model viết; travel-writer-v3 tự động dự phòng
# (breaker mở khi Gemini lỗi 2 lần liên tiếp). Chỉ dùng local: ANSWER_MODEL=travel-writer-v3.
ANSWER_MODEL = os.environ.get("ANSWER_MODEL", "gemini-3.1-flash-lite")
ANSWER_BUDGET_S = float(os.environ.get("ANSWER_BUDGET_S", "12"))   # tối đa thời gian viết câu trả lời
# Gemini (API ngoài) làm model viết: đặt ANSWER_MODEL=gemini-... Key đọc từ file riêng ngoài Git, KHÔNG commit.
# Gemini lỗi / quá tải / hết quota -> circuit breaker mở -> tự dùng ANSWER_LOCAL_MODEL (chạy offline).
GEMINI_KEY_FILE = os.environ.get("GEMINI_KEY_FILE", os.path.join(os.path.expanduser("~"), "agent-config",
                                                                 "gemini-api-key.txt"))
GEMINI_URL = os.environ.get("GEMINI_URL", "https://generativelanguage.googleapis.com/v1beta")
GEMINI_TIMEOUT = float(os.environ.get("GEMINI_TIMEOUT", "8"))
# Model ĐỌC HIỂU câu hỏi (16/12/2026): Gemini là chính, quá NLU_TIMEOUT giây hoặc lỗi -> LLM_MODEL (Qwen local).
# Quay về Qwen: NLU_MODEL=local. So sánh: training/eval_nlu_gemini.py
NLU_MODEL = os.environ.get("NLU_MODEL", "gemini-3.1-flash-lite")
NLU_TIMEOUT = float(os.environ.get("NLU_TIMEOUT", "5"))
# Quota Gemini (gemini_quota.py): số lượt tự giới hạn mỗi ngày / mỗi phút, 0 = không giới hạn. Hạn mức thật của key:
# xem ở https://aistudio.google.com/rate-limit rồi đặt thấp hơn một chút. Google báo 429 kèm số thật thì dùng số đó.
GEMINI_RPD = int(os.environ.get("GEMINI_RPD", "450"))
GEMINI_RPM = int(os.environ.get("GEMINI_RPM", "12"))
GEMINI_QUOTA_DB = os.environ.get("GEMINI_QUOTA_DB", os.path.join(DATA_DIR, "gemini-quota.sqlite"))   # chung cho 2 replica
GEMINI_CACHE = os.environ.get("GEMINI_CACHE", "1") == "1"      # câu hỏi y hệt thì dùng lại kết quả, không tốn lượt
LOCAL_KEEP_ALIVE = os.environ.get("LOCAL_KEEP_ALIVE", "30m")   # giữ Qwen trong GPU để chuyển sang là chạy ngay
ANSWER_LOCAL_MODEL = os.environ.get("ANSWER_LOCAL_MODEL", "travel-writer-v3")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "60"))

# ----- Registry lifecycle tích hợp sẵn (tùy chọn, thay cho Companion) -----
REGISTRY_CREDENTIAL_FILE = os.environ.get(
    "REGISTRY_CREDENTIAL_FILE",
    os.path.join(_CONFIG_DIR, "agent-%s.credential" % AGENT_ID))
REGISTRY_JOIN_TOKEN = os.environ.get("REGISTRY_JOIN_TOKEN")  # chỉ cần lần đầu tạo ID
HEARTBEAT_INTERVAL = 10


def agent_card():
    return {
        "agent_id": AGENT_ID,
        "name": AGENT_NAME,
        "domain": DOMAIN,
        "description": "Lap lich trinh du lich Viet Nam theo ngan sach, thoi tiet va tin tuc. "
                       "Nhan tin qua Broker (pull).",
        "capabilities": CAPABILITIES,
        "endpoint": PULL_ENDPOINT,
        "version": AGENT_VERSION,
    }
