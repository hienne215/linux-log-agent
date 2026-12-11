# Nginx Recovery Demo — laptop, không sudo

Một instance Nginx riêng: **`lla-nginx-demo.service`**, user systemd manager,
**127.0.0.1:8080**. Không dùng VM, không thay `nginx.service` hệ thống/cổng 80.
Giao diện mới ở **http://127.0.0.1:8766/**; giao diện chẩn đoán cũ 8765 được giữ nguyên.
Chạy bằng user thường. Cần runtime Python 3.12/MCP 2.3.0 của dự án, nginx,
bubblewrap và user systemd manager đang có. Không tự cài thêm hay đổi quyền.

## Chạy thử trong 5–10 phút

1. Nếu instance đã có, **không setup lại**. Chạy giao diện từ terminal:

   ```bash
   linux-log-agent user-demo web
   ```

   Nếu báo `PORT_BUSY`, mở trang đang chạy; không kill ứng dụng khác.
   Cài mới một lần khi unit/thư mục chưa tồn tại: `linux-log-agent user-demo setup`.

2. Terminal khác, tạo một lỗi cấu hình và gửi một restart **chỉ user-instance**:

   ```bash
   linux-log-agent user-demo break-config --confirm-break
   ```

   Restart thất bại là chủ đích. Không start/stop Nginx hệ thống.

3. Mở http://127.0.0.1:8766/, hỏi:
   **“Vì sao Nginx demo không chạy? Đọc cấu hình và log thật, chỉ ra file và dòng lỗi.”**
   Bấm **Hỏi AI**. Ứng dụng hiển thị từng bằng chứng ngay khi đọc xong;
   thẻ **Ứng dụng trích xuất** chỉ rõ file/dòng thực từ nginx -t và ID log
   hiện tại khớp với diagnostic. Thiếu log thì ghi chưa đủ. Cả bốn phép đọc
   đều do ứng dụng thêm, không phải AI chọn tool. Sau đó AI giải thích
   nguyên nhân và cách sửa bằng đúng **một request**; không tự sửa cấu hình. Nếu AI trả sai định dạng,
   dùng **Đọc bằng chứng trực tiếp (không AI)**; đây là dự phòng công khai,
   không coi kết quả đó là AI hiểu hoặc chọn tool thành công.

4. Bấm **Đề xuất rollback_config**, xem diff đã che bí mật và hash hai bản.
   **Tự gõ đúng Action ID** rồi bấm **Tôi duyệt và khôi phục** trong 120 giây.
   AI không có tool hoặc token cho đường duyệt. Đề xuất chỉ dành cho config
   thực sự không qua nginx -t và có bản tốt do ứng dụng lưu. Không nhận đường
   dẫn, nội dung config, URL hoặc tên unit từ model. Khi thành công, xem bảng
   trước/sau: cấu hình đạt, user-service active/running, HTTP 200 đúng instance.
   Bản lỗi giữ ở private history; report ghi rõ scope kiểm chứng.

5. Về trạng thái đầu để demo lại:

   ```bash
   linux-log-agent user-demo reset --confirm-reset
   ```

   Mở http://127.0.0.1:8080/. Dừng riêng instance bằng
   `linux-log-agent user-demo stop`. Ctrl+C đóng web và chờ worker đang sở hữu
   thao tác hoàn tất; không ngắt giữa ghi/khôi phục rồi tự gửi lại.

## Không chỉ một lỗi dựng sẵn

Config thật: `~/.local/state/linux-log-agent/user-demo/conf/nginx.conf`.
Thầy có thể sửa một lỗi cú pháp khác rồi chạy:

```bash
linux-log-agent user-demo restart
linux-log-agent user-demo diagnose
# Dự phòng đọc đủ collector thật, không AI:
linux-log-agent user-demo diagnose --direct
```

Ví dụ: sai giá trị `worker_processes`, directive không tồn tại, thiếu dấu `}`.
`nginx -t` thật quyết định lỗi/file/dòng; collector không so với lỗi mẫu.
Journal chỉ đọc đúng user-unit và **InvocationID hiện tại**, tối đa 50 dòng
trong 15 phút; không cam kết đủ lịch sử. Không có log thì nói chưa đủ.

Đây là profile một file tự chứa. `include`, module động, proxy ra ngoài,
đường dẫn ngoài demo và listener khác 127.0.0.1:8080 bị chặn vì an toàn.
Lỗi chạm policy này được báo POLICY_DENIED, không giả là lỗi cú pháp và không
nới quyền để chạy. Không đưa secrets vào config demo. Mức redaction hiện có
không phải bộ phát hiện mọi loại bí mật.

## Rollback và quyền duyệt

`rollback_config` là thao tác ứng dụng riêng, không thêm/bịa canonical MCP
schema và không đưa write tool vào registry read-only. MCP vẫn dùng scaffold,
SDK stdio, Client/Bridge/Coordinator và schema đang có cho bốn tools đọc.
Khôi phục gồm một lần restart cố định user-service; không có tool ghi khác
cho model. Các lệnh break/reset/checkpoint là chuẩn bị lab của người vận hành.

Bản tốt chỉ được ứng dụng lưu sau config hash ổn định, nginx -t đạt,
user-service active/running và HTTP HEAD 200 với marker đúng instance.
Trước khi khôi phục: kiểm checkpoint/hash, chạy lại nginx -t trên bản tốt trong
sandbox mà chưa thay config lỗi, kiểm lại hạn duyệt và hash. File đổi trước
thực thi thì từ chối. Lưu bản lỗi + fsync trước atomic replace, tiêu thụ action
trước side effect, không retry. Nếu restart/transport không rõ kết quả, giữ
unknown và báo lỗi, không giả đã khôi phục thành công. Chỉ trạng thái verified
mới có nghĩa các phép hậu kiểm trong phạm vi demo đạt; không chứng minh sửa
mọi nguyên nhân. Proposal trong RAM mất hiệu lực khi web đóng; audit vẫn lưu.

Web chỉ bind loopback; có Host/Origin/token guard, CSP, giới hạn input và
hiển thị dữ liệu bằng textContent để log không trở thành HTML/script.
Không expose `/api/restore` hoặc browser token trong definitions/context LLM.
**AI và người duyệt chạy cùng UID**: không thể ngăn tiến trình độc hại cùng
user đọc token/sửa file. Hash + lock là chống thay đổi nhầm và replay trong
luồng ứng dụng, không là security boundary chống cùng UID hoặc root.
Không dùng bản demo này làm dịch vụ production hay công bố cổng ra mạng.

## Bằng chứng và đo 10 lượt

Model demo được pin trong `src/agent/user_demo/model.py`; không nhận tên model,
URL, command hay đường dẫn từ câu hỏi/API. Giao diện nạp sẵn model khi khởi động
bằng request messages rỗng (0 token sinh), giữ model 15 phút; không tự tải model.
Có thể chuẩn bị trước khi trình bày:

```bash
linux-log-agent user-demo warmup
```

Một request giải thích/phiên, 45 giây bao gồm startup worker, session 120 giây,
4 read dispatches; cleanup có owner riêng, không retry/fallback âm thầm.
Input model chỉ là projection nhỏ của evidence; ledger/report vẫn giữ bản đầy đủ.
Output tối đa 180 ký tự cho conclusion và 256 token cả JSON; thinking=false.
Các Agent mode khác và benchmark lịch sử không đổi. Lệnh evaluate chọn-tool cũ
được dừng rõ ràng vì demo này không còn lượt model chọn tool; không báo accuracy giả.

Nội dung dòng cấu hình chỉ được đọc thêm nếu hash trùng bản đã nginx -t;
che bí mật trước UI/model. Dấu ngoặc Nginx được biểu diễn rõ trong projection
để không bị hiểu nhầm thành JSON lỗi; không nới bộ lọc bí mật chung.

Ứng dụng dùng regex trên diagnostic **đã validate** để trích file/dòng, gắn với
nginx -t evidence và log hiện tại khớp vị trí. Không trích từ lời AI, không tự
điền dòng khi nginx không cung cấp. Đây không phải độ chính xác của AI.
Đánh giá AI phải chấm riêng lời giải thích **nguyên nhân và cách sửa**, từ output
thật, đối chiếu rubric đã định trước. ID citation resolve không đồng nghĩa đúng
ngữ nghĩa. Không suy từ pytest PASS thành accuracy.

`audit` giữ thời gian từng tool (wall và collector duration), thời điểm thấy
evidence đầu tiên, từng request AI (worker wall, HTTP, load, prompt evaluation,
generation, tokens), toàn phiên và cleanup. Warmup có số đo riêng; model có thể
bị Ollama giải phóng sau keep-alive. Không bảo đảm SLA 5/20 giây hoặc backend
inference đã dừng khi worker bị kill. CPU/GPU phải kiểm bằng `ollama ps` thực tế.

Report ở `~/.local/state/linux-log-agent/user-demo/reports/` (private,
no-overwrite); checkpoint/config lỗi/audit ở `history/`. Evidence ledger giữ
provenance đầy đủ; projection cho AI có giới hạn và ghi rõ clipping. Citation
ID tồn tại không chứng minh toàn bộ nội dung kết luận đúng về ngữ nghĩa.

Tests tập trung:

```bash
PYTHONPATH=src:. .venv/bin/python -B -m pytest -q -p no:cacheprovider tests/user_demo
```

Unit/mock tests kiểm tra chưa duyệt, sai mã, hết hạn, file đổi, thiếu bản tốt,
nginx -t thất bại, backup, replay, no retry, cleanup và HTTP boundary.
Smoke riêng dùng test server độc lập + duyệt mô phỏng, không thêm bypass vào
bản chạy thật; phải phân biệt phần file/nginx/systemd thật với người duyệt
được mô phỏng. Không tự ghi `production-ready` hoặc VM acceptance từ demo.

## Đo thực tế ngày 11/12/2026 (10 ca/model, laptop CPU)

Cùng 10 cấu hình lỗi thật, gồm số worker, số connection, directive không tồn tại
và khai báo trùng. Một lượt giải thích/ca, thinking=false, không retry.
Chấm riêng nguyên nhân và cách sửa từ output model; không cộng file/dòng do ứng dụng trích.

| Chỉ số | Qwen2.5 1.5B Q4_K_M | Qwen3.5 0.8B Q8_0 |
|---|---:|---:|
| Median toàn phiên, model đã nạp | 14.61 s | 10.73 s |
| Median evidence đầu tiên | 1.66 s | 1.69 s |
| Nêu đúng nguyên nhân | 9/10 | 10/10 |
| Cả nguyên nhân và cách sửa hợp lý | 6/10 | 0/10 |
| AI dẫn đủ config + log | 8/10 | 5/10 |
| Ứng dụng trích file/dòng và ghép diagnostic log thật | 10/10 | 10/10 |
| Cleanup hoàn tất | 10/10 | 10/10 |

Giữ mặc định **Qwen2.5 1.5B**. 0.8B nhanh hơn khoảng 26.5% nhưng chỉ nêu nguyên
nhân, không đưa cách sửa trong cả 10 ca. Chấm bằng source/output review theo
rubric, còn chờ Hiền kiểm tra nhận định ngữ nghĩa; không phải nghiệm thu độc lập
của reviewer con người. Citation resolve không chứng minh semantic correctness.
Mục tiêu thời gian 5/20 s đạt trên 20 lượt đã đo với model resident, không là SLA.
Median cũ 51.7635 s dùng hai lượt AI và bộ ca/tiêu chí khác; giữ nguyên benchmark
lịch sử, không gộp số liệu hoặc tuyên bố accuracy tăng từ so sánh này.
