# Team

LAB 19 · Dataset từ environment của bạn. Nhóm 1–3 người · 105 phút trong buổi · nộp 12:45–13:00.

Hai phần: **environment** (task + verifier) và **dataset** (sinh → chấm → lọc). Nộp ba thứ: code, dataset, README một trang. Cách chấm: [RUBRIC.md](RUBRIC.md).

## Thông tin nhóm

- Tên nhóm (`TenNhom`, không dấu, không khoảng trắng): `NguyenHoangTung`
- Lớp: `L3A`
- Nơi nộp (repo, notebook hoặc thư mục; hình thức tự do, miễn người khác mở ra và hiểu được): Thư mục `lab19-shopsql/` ngay trong repo này (xem chi tiết tại [lab19-shopsql/README.md](lab19-shopsql/README.md))
- Task nhóm chọn: **ShopSQL** — Environment phân tích dữ liệu Text-to-SQL trên SQLite in-memory (4 bảng thương mại điện tử, 10 dạng bài SQL phân tích khó) với Execution-based Multi-Snapshot Verifier.

## Thành viên

Họ tên đầy đủ và MSSV của mọi thành viên. Nhóm một người chỉ điền dòng 1; nhóm hai người để trống dòng 3.

Vai do nhóm tự chia theo hai phần của lab:

- **Environment:** task, `reset` / action / `step`, chỗ model làm việc.
- **Verifier:** code trả PASS hoặc FAIL kèm lý do, và một ca đã thử lừa verifier (kết quả, và cách vá nếu lách được).
- **Dataset và README:** số lượt sinh, số giữ, vài mẫu bị loại kèm lý do, giới hạn còn thiếu.

| STT | Họ và tên | MSSV | Vai |
| --: | --------- | ---- | --- |
|   1 | Nguyễn Hoàng Tùng | 2A202603481 | Toàn bộ (Environment, Verifier, Dataset và README) |
|   2 |           |      |     |
|   3 |           |      |     |

## Cá nhân

Mỗi thành viên tự viết một mục bên dưới (chép mẫu, đổi tiêu đề thành họ tên không dấu và MSSV, ví dụ `## NguyenVanAn-20241234`).

## NguyenHoangTung-2A202603481

### Phần việc phụ trách

Thực hiện độc lập (nhóm 1 người) cả 2 phần của Lab trong thư mục `lab19-shopsql/`:
- **Phần 1 (Environment & Verifier):** `lab19-shopsql/env.py`, `lab19-shopsql/verifier.py`, `lab19-shopsql/redteam.py`.
- **Phần 2 (Sinh, chấm, lọc Dataset & Báo cáo):** `lab19-shopsql/generate.py`, `lab19-shopsql/outputs/*`, `lab19-shopsql/README.md`.

### Đóng góp cụ thể

- **Environment (`env.py`):** Xây dựng SQLite environment 4 bảng (`customers`, `products`, `orders`, `order_items`) sinh dữ liệu deterministic theo `seed` kèm 1 **hidden DB snapshot** (`seed + 100000`). Sau Pilot 1 (bộ 10 bài trung bình đạt 20/20 = 100% PASS trên `gemini-3.5-flash-lite`, không có tín hiệu DPO/RL), nâng cấp lên 10 template SQL phân tích khó (Pareto cumulative share, Gaps-and-Islands chuỗi tháng liên tiếp, Rolling 30-day window, inter-order gap, market-basket pairs, `DENSE_RANK` top-2, First vs Repeat revenue...) và kiểm chứng 30/30 task có `reference_sql` giải được.
- **Verifier & Red-team (`verifier.py`, `redteam.py`):** Verifier chấm bằng thực thi SQL và so sánh kết quả với `reference_sql`. Đã thử 8 ca biên/exploit trên `verify_v1` (naive) vs `verify_v2` (đã vá): `v1` bị lừa 3/8 ca (hardcode đáp án qua `SELECT ... UNION ALL`, spam nhiều block SQL, chèn `DELETE` side-effect). `v2` đã vá sạch 8/8 ca bằng: (1) chạy kiểm chéo trên Hidden DB Snapshot, (2) ép đúng 1 block ` ```sql ` và 1 statement, (3) `sqlite3.set_authorizer` chỉ cho phép `SELECT` read-only, và (4) `set_progress_handler` giới hạn 200,000 bước VM chống query treo/DoS.
- **Dataset (`generate.py`, `outputs/`):** Sinh **60 lượt** (20 task `seeds 0–19` × 3 lượt, `gemini-3.5-flash-lite`, `temperature = 1.0`, `max_tokens = 512`). Kết quả `verify_v2`: **44/60 PASS (73.3%)**, giữ **36 mẫu SQL duy nhất** sau dedupe (`outputs/dataset_pass.jsonl`), tạo được **6 cặp DPO** (`outputs/dataset_dpo_pairs.jsonl`) từ 6 task có cả PASS & FAIL, lưu mẫu đại diện trong **16 lượt FAIL** (`outputs/dataset_fail_samples.jsonl`) với phân tích lỗi cụ thể (`missing_sql_block`: 9 do cắt cụt ở `max_tokens=512`; `sql_operational_error`: 5 do `COUNT(DISTINCT) OVER()` không hỗ trợ trong SQLite và `ambiguous column name`; `wrong_result_primary`: 2 do lỗi logic `MIN(order_date), MIN(id)`). Chấm chéo thủ công 10 mẫu đầu trong tập PASS: đồng ý 10/10.
- **Ghi chú công cụ:** Có sử dụng AI coding assistant để hỗ trợ viết code; cá nhân đã kiểm thử, đọc mẫu lỗi và kiểm chứng toàn bộ logic environment, verifier và số liệu.

### Bằng chứng

- Mã nguồn & báo cáo: `lab19-shopsql/env.py`, `lab19-shopsql/verifier.py`, `lab19-shopsql/redteam.py`, `lab19-shopsql/generate.py`, `lab19-shopsql/README.md`.
- Dữ liệu & số liệu: `lab19-shopsql/outputs/raw_rollouts.jsonl`, `lab19-shopsql/outputs/dataset_pass.jsonl`, `lab19-shopsql/outputs/dataset_dpo_pairs.jsonl`, `lab19-shopsql/outputs/dataset_fail_samples.jsonl`, `lab19-shopsql/outputs/stats.json`.
- Lệnh kiểm chứng và tính lại toàn bộ số liệu (không cần API key, chỉ dùng Python 3.12 stdlib):
  ```bash
  cd lab19-shopsql
  python env.py                  # Kiểm chứng 30/30 task giải được
  python redteam.py              # Kiểm chứng red-team: v1 5/8 -> v2 8/8
  python generate.py --rescore   # Tính lại 60 lượt -> 44 PASS (73.3%), 36 dedupe, 6 DPO, 16 FAIL
  ```
- Tình trạng phần chưa làm/giới hạn: Chưa mở rộng sang task ghi dữ liệu (`INSERT`/`UPDATE`/`DELETE`) nhiều lượt và cần nâng `max_tokens` lên 1024 ở lần sinh sau để tránh 9 ca bị cắt cụt (đã ghi rõ trong mục 5 của `lab19-shopsql/README.md`).
