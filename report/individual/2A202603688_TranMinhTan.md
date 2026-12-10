# Báo cáo Day 24 · Track 3 · Trần Minh Tân · 2A202603688

Fork: https://github.com/minhtantran99/K5-L3A-Track3-Day24-TranMinhTan-2A202603688-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: ghi nhận ở commit này trước khi chạy `fault=0`, `fault=0.05`, `fault=0.2`.

Với cấu hình `RetryPolicy(max_attempts=3)` trên khoảng 398 logical requests (trung bình ~4 tool calls/case cho 100 case):

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không tiêm lỗi 503 nên mọi lời gọi MCP đều thành công ngay ở lần thử đầu tiên (`attempt=1`). |
| `fault=0.05` | 21 | 0 | Với xác suất lỗi $p = 0.05$ mỗi lời gọi, số retry kỳ vọng cho 398 requests là $398 \times (0.05 + 0.05^2) \approx 20.9$. Xác suất 3 lần liên tiếp cùng lỗi là $0.05^3 = 0.000125$, nên số case fallback kỳ vọng $\approx 0.05$ (gần như chắc chắn bằng 0). |
| `fault=0.2` | 96 | 3 | Với $p = 0.2$, số retry kỳ vọng là $398 \times (0.2 + 0.2^2) \approx 95.5$. Xác suất vượt quá `max_attempts=3` trên một lời gọi là $0.2^3 = 0.008$, nên trên 398 lời gọi kỳ vọng có $398 \times 0.008 \approx 3.18$ case bị rơi về fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>
