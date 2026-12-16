"""Replication kiểu active-passive + bầu leader bằng lease của Registry (chạy với `run --register --replica`).

Chạy 2 bản agent cùng Agent ID (vd. laptop + VPS, hoặc 2 tiến trình trên một máy với PORT/STATE_DIR khác).
Tại một thời điểm chỉ MỘT bản là LEADER: nhận tin từ Broker + heartbeat Registry. Bản còn lại là STANDBY.

  STANDBY  : không nhận tin, không heartbeat (Registry cấm 2 lifecycle cùng chạy cho một ID).
             Cứ CHECK_S giây hỏi Registry trạng thái của ID (failure detector dựa trên lease):
               - ONLINE / SUSPECT               -> leader còn sống (SUSPECT = heartbeat trễ, chưa chắc chết)
               - UNREACHABLE/OFFLINE/NOT_FOUND  -> leader đã mất lease (chết, treo, mất mạng)
                 CONFIRM lần liên tiếp          -> chờ theo độ ưu tiên (REPLICA_PRIORITY x PRIORITY_GAP_S
                                                   + jitter), HỎI LẠI, vẫn chưa ai lên thì PROMOTE
               - None (không hỏi được Registry) -> KHÔNG kết luận gì (có thể chính mình bị cô lập)
  LEADER   : heartbeat như thường. Hai cơ chế tự lùi (DEMOTE) để không có 2 leader:
               1. Fencing qua Agent Card: lúc register mỗi bản ghi tên mình ("[replica X]") vào description.
                  Leader đọc lại card định kỳ; thấy tên bản KHÁC -> bản kia đăng ký sau -> mình lùi.
                  Nếu 2 bản lỡ promote cùng lúc, bản đăng ký sau cùng thắng, bản kia tự lùi -> hội tụ 1 leader.
               2. Lease của mình hết hạn mà ID lại đang ONLINE -> bản kia đã lên thay -> lùi, không giành lại.

Khởi động luôn ở STANDBY: bản leader cũ vừa khởi động lại sẽ không giành quyền của leader đang sống.
Sau một lần crash, lease cũ còn hiệu lực tối đa 30s nên bản mới chờ hết lease rồi mới lên (đúng ngữ nghĩa lease).

An toàn khi vẫn lỡ có 2 leader trong chốc lát (vd. mạng chập chờn): Broker giao mỗi tin cho một bên
kéo (competing consumers), response có message_id tất định (uuid5 theo request) nên Broker từ chối bản
response thứ hai -> người hỏi không nhận trùng. Lựa chọn ở đây ưu tiên tính sẵn sàng (AP) và dựa vào
idempotency để giữ an toàn, thay vì dừng hẳn dịch vụ khi Registry tạm không trả lời.
"""

import os
import random
import socket
import threading
import time

import config
import registry_client
from obs import log_event

CHECK_S = 3
CONFIRM = 2
FENCE_EVERY = 2                       # leader kiểm tra card mỗi FENCE_EVERY * CHECK_S giây
PRIORITY_GAP_S = 8                    # bản ưu tiên thấp hơn chờ thêm chừng này trước khi lên
ALIVE = ("ONLINE", "SUSPECT")


class Replica:
    def __init__(self, broker, lifecycle, name=None, priority=None):
        self.name = name or os.environ.get("REPLICA_NAME") or "%s:%d" % (socket.gethostname(), config.HTTP_PORT)
        self.priority = int(os.environ.get("REPLICA_PRIORITY", "0") if priority is None else priority)
        self.tag = "[replica %s]" % self.name
        self.broker = broker
        self.lifecycle = lifecycle
        self.role = "STANDBY"
        self.since = time.time()
        self.promotions = 0
        self.last_seen = None
        self._lock = threading.Lock()
        lifecycle.on_lease_lost = lambda: self.demote("mất lease, ID đang ONLINE ở bản khác")
        card = dict(lifecycle.card)
        card["description"] = "%s %s" % (card.get("description", ""), self.tag)   # dấu fencing
        lifecycle.card = card

    def info(self):
        return {"role": self.role, "name": self.name, "priority": self.priority, "since_s": int(time.time() - self.since),
                "promotions": self.promotions, "registry_status_seen": self.last_seen}

    def promote(self, reason):
        with self._lock:
            if self.role == "LEADER":
                return
            self.broker.resume()
            for _ in range(20):                    # chờ kết nối Broker rồi mới báo ONLINE
                if self.broker.connected:
                    break
                time.sleep(0.5)
            try:
                self.lifecycle.start()
            except Exception as err:               # register lỗi -> quay lại standby, thử lại sau
                self.broker.pause()
                log_event("replica.promote.error", error=str(err)[:200])
                return
            self.role, self.since = "LEADER", time.time()
            self.promotions += 1
            log_event("replica.promote", reason=reason, replica=self.name, priority=self.priority)

    def demote(self, reason):
        with self._lock:
            if self.role != "LEADER":
                return
            self.broker.pause()
            self.lifecycle.pause()
            self.role, self.since = "STANDBY", time.time()
            log_event("replica.demote", reason=reason, replica=self.name)

    def _try_promote(self, seen):
        """Chờ theo độ ưu tiên + jitter rồi hỏi lại: nếu bản khác đã lên trong lúc chờ thì thôi."""
        wait = self.priority * PRIORITY_GAP_S + random.uniform(0, 1.5)
        log_event("replica.candidate", seen=seen, wait_s=round(wait, 1), replica=self.name)
        time.sleep(wait)
        st = registry_client.current_status(config.AGENT_ID)
        if st is None or st in ALIVE:
            log_event("replica.yield", seen_after_wait=st, replica=self.name)
            return
        self.promote("registry status=%s" % st)

    def _check_fence(self):
        card = registry_client.get_card(config.AGENT_ID)
        if not card:
            return                           # không hỏi được -> không kết luận
        desc = card.get("description") or ""
        if "[replica " in desc and self.tag not in desc:
            other = desc[desc.index("[replica "):]
            self.demote("card đang mang %s (bản đó đăng ký sau)" % other)

    def run(self, stop):
        log_event("replica.start", role=self.role, replica=self.name, priority=self.priority, check_s=CHECK_S)
        misses, first, tick = 0, True, 0
        while not stop.is_set():
            tick += 1
            if self.role == "STANDBY":
                st = registry_client.current_status(config.AGENT_ID)
                self.last_seen = st
                if st is None or st in ALIVE:
                    misses = 0                     # còn sống / không biết -> không hành động
                else:
                    misses += 1
                    # lúc mới khởi động mà ID đã không ONLINE thì không cần chờ xác nhận lần 2
                    if first or misses >= CONFIRM:
                        self._try_promote(st)
                        misses = 0
                first = False
            elif tick % FENCE_EVERY == 0:
                self._check_fence()
            stop.wait(CHECK_S)
