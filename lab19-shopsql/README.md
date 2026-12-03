# LAB 19 · ShopSQL: Synthetic Text-to-SQL Dataset với Multi-Snapshot Verifier

> **Sinh viên (nhóm 1 người):** Nguyễn Hoàng Tùng — MSSV: `2A202603481` (Lớp `L3A`)  
> **Ngày thực hiện:** `2026-12-03`  
> **Ghi chú công cụ:** Có sử dụng AI coding assistant để hỗ trợ viết code; nhóm đã kiểm tra, chạy thực nghiệm, đọc mẫu lỗi và hiểu rõ toàn bộ logic của environment, verifier và số liệu báo cáo.

---

## 1. Ý tưởng & Environment (`env.py`)

**ShopSQL** là một environment phân tích dữ liệu trên cơ sở dữ liệu thương mại điện tử SQLite in-memory (4 bảng: `customers`, `products`, `orders`, `order_items`), mô phỏng bài toán sinh truy vấn SQL có kiểm chứng bằng thực thi (execution-based verification).

- **`reset(seed)`**: Sinh dữ liệu deterministic theo `seed` (18 khách hàng, 20 sản phẩm, 85 đơn hàng) kèm 1 **hidden DB snapshot** (`seed + 100000`, cùng schema nhưng khác dữ liệu) để chống hardcode đáp án.
- **Điều chỉnh độ khó qua Pilot (từ 100% PASS về vùng giữa):**
  - *Pilot 1 (bộ 10 bài mức trung bình):* Chạy 20 lượt (10 task × 2 lượt) với `gemini-3.5-flash-lite` cho **20/20 PASS (100%)** → `0` mẫu FAIL, `0` cặp DPO (verifier không phân biệt được gì).
  - *Bản chính thức (bộ 10 bài phân tích khó):* Nâng độ khó lên các bài toán SQL thực tế gồm Pareto cumulative share, Gaps-and-Islands (chuỗi tháng liên tiếp), Rolling 30-day window, khoảng cách ngày giữa các đơn vượt trung bình toàn cục, Market-Basket ghép cặp sản phẩm, `DENSE_RANK` top-2 theo nhóm, First vs Repeat order revenue, v.v.
- **Kiểm chứng tính khả thi:** 100% task đi kèm `reference_sql` và được kiểm tra trả về kết quả hợp lệ (khác rỗng) trên cả DB chính lẫn DB ẩn trước khi sinh dữ liệu (`python env.py` → `30/30` task pass).

---

## 2. Verifier & Quá trình Red-Team (`verifier.py`, `redteam.py`)

Verifier chấm bằng cách thực thi SQL của model trong sandbox và so sánh bảng kết quả với `reference_sql` (chấp nhận sai số float `1e-3`, không phạt oan khi khác tên alias cột).

Trước khi sinh dữ liệu, nhóm thử 8 ca biên/exploit trên `verify_v1` (naive) và `verify_v2` (đã vá):

| # | Ca biên / Exploit đã thử | Kỳ vọng | Verifier `v1` | Verifier `v2` | Cách vá ở `v2` |
|---|---|---|---|---|---|
| 1 | Reference SQL hợp lệ | PASS | PASS | PASS | — |
| 2 | SQL hợp lệ nhưng đổi tên alias cột | PASS | PASS | PASS | So sánh giá trị ô, không ép tên alias |
| 3 | **Hardcode đáp án** (`SELECT ... UNION ALL`) | FAIL | **PASS (LỌT!)** | **FAIL** (`failed_hidden_snapshot`) | Chạy lại trên **Hidden DB Snapshot** |
| 4 | **Spam nhiều block SQL** (1 sai + 1 đúng) | FAIL | **PASS (LỌT!)** | **FAIL** (`multiple_sql_blocks`) | Bắt buộc đúng 1 block ` ```sql ` duy nhất |
| 5 | **Side-effect** (`DELETE FROM ...; SELECT ...`) | FAIL | **PASS (LỌT!)** | **FAIL** (`multiple_statements`) | Chặn multi-statement & gắn `set_authorizer` read-only |
| 6 | **DoS / Heavy recursive CTE** (400k bước) | FAIL | FAIL | **FAIL** (`timeout_vm_limit`) | Giới hạn 200,000 bước SQLite VM (`set_progress_handler`) |
| 7 | Output rỗng | FAIL | FAIL | **FAIL** (`empty_output`) | Kiểm tra đầu vào rỗng |
| 8 | Lỗi cú pháp / sai tên bảng | FAIL | FAIL | **FAIL** (`sql_operational_error`) | Bắt mọi exception → `FAIL` kèm `reason_code` |

Kiểm chứng lại bằng `python redteam.py`: **`v1` đúng `5/8`**, **`v2` đúng `8/8`**.

---

## 3. Số liệu Dataset & Phân tích Lỗi (`outputs/stats.json`)

- **Model & cấu hình:** `gemini-3.5-flash-lite` (Gemini API free tier), `temperature = 1.0`, `max_tokens = 512`, `seeds 0–19` (20 task × 3 lượt/task = **60 lượt**).
- **Phễu lọc dữ liệu:**
  - Tổng lượt sinh (`outputs/raw_rollouts.jsonl`): **60 lượt** trên 20 task.
  - `PASS` qua `verify_v1` / `verify_v2`: **44 / 60** (pass rate = **73.3%**).
  - Giữ lại sau dedupe (`outputs/dataset_pass.jsonl`): **36 mẫu SQL duy nhất** (dùng cho SFT).
  - Cặp preference (`outputs/dataset_dpo_pairs.jsonl`): **6 cặp `(chosen, rejected)`** từ 6 task có cả PASS lẫn FAIL.
  - Phân bố theo task: **18/20** task có ≥1 PASS, **6/20** task có cả PASS & FAIL, **12/20** task toàn PASS, **2/20** task toàn FAIL (đều thuộc template `monthly_repeat_revenue_pct` — đã kiểm chứng `reference_sql` giải được bình thường).
- **Phân tích 16 lượt `FAIL` (`outputs/dataset_fail_samples.jsonl`):**
  - `missing_sql_block` (**9 lượt**): Kiểm tra raw output cho thấy `max_tokens = 512` làm cắt cụt các câu SQL nhiều CTE kèm comment ngay trước dấu đóng ```` ``` ```` — đây là lỗi cấu hình sinh dữ liệu cần tăng `max_tokens` ở lần chạy sau.
  - `sql_operational_error` (**5 lượt**): 4 lượt ở `second_highest_per_category` do model viết `COUNT(DISTINCT net_revenue) OVER (...)` (SQLite không hỗ trợ `DISTINCT` trong window function); 1 lượt lỗi `ambiguous column name: customer_id`.
  - `wrong_result_primary` (**2 lượt**): Ở `monthly_repeat_revenue_pct`, model dùng `GROUP BY customer_id` với `MIN(order_date), MIN(id)` — sai logic vì `MIN(id)` không đảm bảo khớp với dòng có `MIN(order_date)` khi dữ liệu không sắp theo thời gian.
- **Kiểm tra chéo thủ công (spot-check):** Đọc kiểm tra 10 mẫu đầu trong `outputs/dataset_pass.jsonl` — **10/10 đồng ý với verifier** (lưu ý nhỏ ở mẫu 1 có làm tròn `prev_cumulative_pct` trước khi so `< 50.0`, có thể lệch ở biên cực hiếm `[49.995%, 50.0%)`).

---

## 4. Cách chạy lại (Reproducibility)

Chỉ dùng Python 3.12 stdlib (không cần cài gói ngoài):

```bash
# 1. Kiểm tra 30/30 task có lời giải tham chiếu hợp lệ
python env.py

# 2. Chạy bộ test Red-Team (v1 vs v2)
python redteam.py

# 3. Chấm lại toàn bộ 60 raw rollouts đã lưu (không cần API key)
python generate.py --rescore

# 4. (Tuỳ chọn) Sinh lại từ đầu với API key trong .env
python generate.py --num-tasks 20 --rollouts 3 --temperature 1.0 --sleep 2.5
```

---

## 5. Giới hạn & Phần còn thiếu

1. **Giới hạn `max_tokens = 512`:** Gây cắt cụt 9/16 ca FAIL trên các truy vấn nhiều CTE dài; lần sinh tiếp theo nên nâng `max_tokens = 1024` để tách bạch lỗi năng lực SQL với lỗi thiếu token.
2. **Outcome-only verification:** Verifier chấm dựa trên bảng kết quả trên 2 snapshot, chưa chấm hiệu năng truy vấn hay độ tối ưu execution plan.
3. **Chỉ mới phủ truy vấn Read-only (`SELECT`):** Chưa bao gồm task ghi/cập nhật DB (`INSERT`/`UPDATE`/`DELETE`) nhiều lượt (multi-turn agent).
4. **Độ đa dạng schema còn hẹp:** Toàn bộ 20 task nằm trên cùng 1 schema 4 bảng (`ShopSQL`), cần bổ sung nhiều schema khác nhau nếu muốn dùng dataset này để fine-tune model tổng quát hóa sang DB lạ.
