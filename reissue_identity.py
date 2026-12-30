"""Tạo lại card team_09_travel trên Registry để nhận Identity client_secret (giống thao tác trên Dashboard).

Card tạo trước khi Registry tự cấp secret thì không có client_secret; Dashboard chỉ trả secret khi TẠO card mới.
Script: (1) sao lưu ownership credential cũ, (2) DELETE card cũ bằng credential đó, (3) POST card mới bằng join token
-> Registry trả ownership credential mới + identity_client_secret (registry_client tự lưu vào agent-config, quyền riêng),
(4) đổi thử JWT ở Identity, (5) xóa file join token.
KHÔNG in join token / credential / client_secret / JWT ra màn hình hay log.

Chuẩn bị: lưu join token (xin nhóm vận hành Registry) vào  %USERPROFILE%\\agent-config\\join-token.txt
Chạy:     python reissue_identity.py --yes
"""

import os
import shutil
import sys
import time
import urllib.parse

import config
import registry_client
from obs import log_event

JOIN_FILE = os.path.join(os.path.dirname(config.REGISTRY_CREDENTIAL_FILE), "join-token.txt")


def main():
    if "--yes" not in sys.argv:
        sys.exit("Thao tác này XÓA card %s rồi tạo lại. Chạy lại với --yes để xác nhận." % config.AGENT_ID)
    if not os.path.exists(JOIN_FILE):
        sys.exit("Chưa có join token. Lưu token vào %s (không dán vào chat)." % JOIN_FILE)
    join = open(JOIN_FILE, encoding="utf-8-sig").read().strip()
    if not join:
        sys.exit("File join token rỗng.")
    cred_file = config.REGISTRY_CREDENTIAL_FILE
    if not os.path.exists(cred_file):
        sys.exit("Không thấy ownership credential cũ (%s) để xóa card." % cred_file)
    old = open(cred_file, encoding="utf-8").read().strip()

    backup = cred_file + ".bak-%s" % time.strftime("%Y%m%d-%H%M%S")
    shutil.copy2(cred_file, backup)
    print("1/4 Đã sao lưu credential cũ ->", backup)

    status, body = registry_client._call("DELETE", "/v1/agents/" + urllib.parse.quote(config.AGENT_ID),
                                         headers={"Authorization": "Bearer " + old})
    if status not in (200, 202, 204, 404):
        sys.exit("Xóa card thất bại HTTP %s: %s. Card cũ vẫn còn, chưa thay đổi gì." % (status, body))
    print("2/4 Đã xóa card cũ (HTTP %s)" % status)
    log_event("registry.card.deleted", http=status, agent_id=config.AGENT_ID)

    os.replace(cred_file, cred_file + ".old")      # để Lifecycle tạo mới bằng join token thay vì re-register
    lc = registry_client.Lifecycle(join_token=join)
    try:
        lc.register()
    except Exception as err:
        os.replace(cred_file + ".old", cred_file)
        sys.exit("Tạo card mới thất bại: %s\nCard cũ ĐÃ bị xóa: sửa join token rồi chạy lại ngay." % err)
    os.remove(cred_file + ".old")
    has_secret = os.path.exists(config.IDENTITY_SECRET_FILE)
    print("3/4 Đã tạo card mới, lưu credential mới%s" % (" + Identity client_secret" if has_secret else
                                                         " (Registry KHÔNG trả client_secret!)"))
    os.remove(JOIN_FILE)
    print("    Đã xóa file join token.")

    if has_secret:
        import identity_client
        tc = identity_client.TokenClient()
        tc.token()
        info = tc.info()
        print("4/4 Đổi JWT thành công (token chỉ giữ trong RAM), còn hạn %ss" % info.get("expires_in_s"))
    print("XONG. Bật lại agent bằng start_agent.cmd.")


if __name__ == "__main__":
    main()
