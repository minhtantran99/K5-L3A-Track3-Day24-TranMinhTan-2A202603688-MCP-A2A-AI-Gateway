# Báo cáo Day 24 · Track 3 · Trần Minh Tân · 2A202603688

Fork: https://github.com/minhtantran99/K5-L3A-Track3-Day24-TranMinhTan-2A202603688-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `3966b48` (`Du doan thi nghiem va hoan thien workflow.py`, commit trước khi chạy `fault=0`, `fault=0.05`, `fault=0.2`).

Với cấu hình `RetryPolicy(max_attempts=3)` trên khoảng 398 logical requests (trung bình ~4 tool calls/case cho 100 case):

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không tiêm lỗi 503 nên mọi lời gọi MCP đều thành công ngay ở lần thử đầu tiên (`attempt=1`). |
| `fault=0.05` | 21 | 0 | Với xác suất lỗi $p = 0.05$ mỗi lời gọi, số retry kỳ vọng cho 398 requests là $398 \times (0.05 + 0.05^2) \approx 20.9$. Xác suất 3 lần liên tiếp cùng lỗi là $0.05^3 = 0.000125$, nên số case fallback kỳ vọng $\approx 0.05$ (gần như chắc chắn bằng 0). |
| `fault=0.2` | 96 | 3 | Với $p = 0.2$, số retry kỳ vọng là $398 \times (0.2 + 0.2^2) \approx 95.5$. Xác suất vượt quá `max_attempts=3` trên một lời gọi là $0.2^3 = 0.008$, nên trên 398 lời gọi kỳ vọng có $398 \times 0.008 \approx 3.18$ case bị rơi về fallback. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở `fault=0`: dự đoán khớp hoàn toàn (`retries=0`, `fallback_cases=0`).
- Ở `fault=0.05`: dự đoán `retries=21` hơi thấp hơn thực tế `retries=28` (sai số do biến động ngẫu nhiên Bernoulli trên 398 lời gọi); `fallback_cases=0` khớp hoàn toàn.
- Ở `fault=0.2`: dự đoán `retries=96` rất sát thực tế `retries=95`; dự đoán `fallback_cases=3` cao hơn thực tế `fallback_cases=1` (`L3A_MOCK_077`) do số lượng mẫu 395 requests có phương sai tự nhiên và `L3A_MOCK_077` dừng sớm ngay ở `get_order` nên không phát sinh thêm các request sau đó (`requests` giảm từ 398 xuống 395).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`, `fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `d4da6b743494` | 398 | 398 | 0 | 0 | 0 |
| `fault=0.05` | `d4da6b743494` | 398 | 426 | 28 | 0 | 0 |
| `fault=0.2` | `d4da6b743494` | 395 | 490 | 95 | 1 | 1 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Với `max_attempts=3` (tối đa 2 lần retry mỗi logical request), ở điều kiện `fault=0.05`, hệ thống có `retries=28` nhưng `failures=0` và `fallback_cases=0` trên toàn bộ 100 case (`398` requests) — tức retry che phủ hoàn toàn lỗi 503 ở mức 5%. Khi tăng lên `fault=0.2`, bắt đầu xuất hiện `failures=1` và `fallback_cases=1` (`L3A_MOCK_077`), cho thấy 3 lần thử không còn đủ để che phủ khi xác suất lỗi liên tiếp $p^3 = 0.008$ trở nên đáng kể.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Mỗi lần retry gửi thêm 1 request thực tế tới MCP server trong khi `requests` chỉ đếm logical call từ agent. Do đó `server_calls = requests + retries` (khi `cache_hits=0` và `inflight_joins=0`): ở `fault=0`, `server_calls - requests = 398 - 398 = 0`; ở `fault=0.05`, `server_calls - requests = 426 - 398 = 28` (bằng đúng `retries=28`); ở `fault=0.2`, `server_calls - requests = 490 - 395 = 95` (bằng đúng `retries=95`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Ở `fault=0.2`, case `L3A_MOCK_077` bị fallback do `get_order` gặp lỗi `503 service unavailable, try again` sau 3 lần thử (`GatewayError[transient]`). Kết luận của `L3A_MOCK_077` bị hạ cấp thành `insufficient_evidence` (`case_status="needs_investigation"`, `confidence=0.2`, `recommended_refund_brl=0.0`, `verification_completed` với `FALLBACK_TOOL_TRANSIENT`) thay vì kết luận nghiệp vụ thật, và không gọi tiếp các tool sau đó (làm tổng `requests` giảm từ `398` xuống `395`).

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- Kịch bản `server_503_twice`: ở chế độ **naive**, khi `get_order` trả về `503 service unavailable`, hệ thống **CRASH** ngay ở lần gọi đầu (`calls=1`). Trong `resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` / `"unavailable"` thuộc `ErrorKind.TRANSIENT` (theo `TRANSIENT_MARKERS`), và `_call_with_retry()` thực hiện retry tối đa `max_attempts=3` với exponential backoff + jitter (`RetryPolicy.delay()`), giúp kịch bản `server_503_twice` hoàn thành **OK** sau `2` lần retry (`calls=4`).
- Kịch bản `duplicate_calls`: ở chế độ **naive**, các lời gọi lặp gửi thẳng lên server (`calls=5`), còn ở **resilient**, `ResilientGateway.call()` dùng `idempotency_key(case_id, tool_name, arguments)` để cache kết quả và gộp các lời gọi song song qua `_inflight`, giảm xuống còn `2` lần gọi server (`dedup=3`).

## 3. Phân tích 3 case

Dữ liệu trích từ lần chạy sạch `note=final` (`fault=0`, `398` requests, `0` fallback).

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách**: `"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"`
- **Luồng agent & tool**: `coordinator` giao `order-agent` (`LOOKUP_ORDER`), gọi `get_order(case_id="L3A_MOCK_007", order_id="17730abfa8d9d28e57620c6e99043790")` và nhận được `data.found=false` với `evidence_ref`: `ev_MOCK_w7SsdSthau9bdZwBAOxoFN9Zz1Y_PYaN`. `order-agent` emit `tool_result_consumed` và `handoff` (`ORDER_NOT_FOUND`). `verifier` kiểm tra và emit `verification_completed` (`PASS`).
- **Kết luận & confidence**: `primary_issue="insufficient_evidence"`, `case_status="needs_investigation"`, `confidence=0.2`, `recommended_refund_brl=0.0`, `resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"]`. Bằng chứng `found=false` là bằng chứng hợp lệ chứng minh đơn không tồn tại trong hệ thống, nên không được đoán hay bịa kết luận.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

- **Lời khách**: `"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."`
- **Luồng agent & tool**:
  1. `order-agent` gọi `get_order` (`ev_MOCK_j47d7Dv0h0TfUcNKyTEajkzTxQ3xdYSC`) và `get_order_items` (`ev_MOCK_T5HqRKMXlBbyO6f9lQrbDgcHjBUjnJhy`), thu được `freight_value = 14.1` BRL.
  2. `shipment-agent` gọi `get_shipment` (`ev_MOCK_m2JRqHGSPZD94bgu_jb2judQ8hBWM4DC`) cho `shp_e7b02ba14ca27a5b` (`carrier_id="carrier_loggi"`). Phát hiện `order.order_delivered_customer_date` khác `shipment.delivered_at`.
  3. `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_P_lFkBK1laGYiNH8BK6oEiEfhuO4fDsN`), ghi nhận `data_conflicts` chọn `shipment` (`AUTHORITATIVE_CARRIER_TRACKING`).
  4. So sánh ngày giao chuẩn của `shipment` trễ hơn ngày hẹn nhưng `handed_to_carrier_at` đúng hạn `shipping_limit_date`, nên `shipment-agent` handoff `LATE_DELIVERY_LOGISTICS`; `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_rSOjtu2sYRA-cCALxBuP9AFU9NqeAD9i`).
- **Kết luận & confidence**: `primary_issue="late_delivery_logistics"`, `case_status="action_required"`, `confidence=0.95`, `responsible_parties=[{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, hoàn `14.1` BRL (`LATE_DELIVERY_FREIGHT_REFUND`).

### 3.3 Một case ban đầu phân loại chưa chuẩn: `L3A_MOCK_045`

- **Lời khách**: `"I never received order 710f37eedfb2fb87e94a613ba119a086. Refund me now."`
- **Vấn đề ban đầu & cách sửa**: Ở bản chạy `dev` đầu tiên, `_classify_claim_intent()` chưa có từ khóa `"never received"` nên case này được điều hướng sang `payment-agent` (gọi `get_payments`) và kết luận `unsupported_claim` dựa trên không có lỗi thanh toán (`NO_BILLING_OR_DELIVERY_ISSUE`). Tuy nhiên, lời khiếu nại liên quan đến việc chưa nhận được hàng; nếu đơn đã giao đúng hạn thì bằng chứng trực tiếp phải là `get_shipment` chứ không phải `get_payments`. Sau khi bổ sung `"never received"`, `"not received"`, `"did not receive"` vào nhánh `late_delivery` trong `_classify_claim_intent()`, `L3A_MOCK_045` được `shipment-agent` gọi `get_shipment` (`ev_MOCK_hkTRIbjf-YDBw8RgT-XTLg3Kxxs3ZSzf`, `shp_9c2be591a9b5e0ad`) và `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_-9lXwplk9lvmZ1IuJ9zGyn2t-Bzb4KXt`), kết luận `unsupported_claim` (`DELIVERED_WITHIN_ESTIMATE`, `case_status="no_action"`, `confidence=0.95`, `0.0` BRL) với đầy đủ bằng chứng giao hàng (`ev_MOCK_sCONozSWP-FZ_1VZv2jrb0LBi2qnnWkp`, `ev_MOCK_72_ctiKscs_2Wtl_s6rMxaJP0Y4CPzaV`, `ev_MOCK_hkTRIbjf-YDBw8RgT-XTLg3Kxxs3ZSzf`, `ev_MOCK_-9lXwplk9lvmZ1IuJ9zGyn2t-Bzb4KXt`).

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các tình huống `duplicate_charge`, `payment_mismatch`, `refund_failed` và xung đột nguồn là dữ liệu tổng hợp theo mẫu cố định, nên quy tắc phát hiện hiện tại có thể chưa bao phủ các biến thể phức tạp ngoài thực tế (như hoàn tiền một phần nhiều lần hoặc chargeback ngân hàng). |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại từ khóa `_classify_claim_intent()` hoạt động tốt trên mẫu câu tiếng Anh chuẩn nhưng sẽ giảm độ chính xác nếu gặp tin nhắn thật đa ngôn ngữ, viết tắt, sai chính tả hoặc nhiều ý định lồng nhau. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi tiêm độc lập theo xác suất Bernoulli ở local không phản ánh các sự cố có tương quan ngoài thực tế (như nghẽn mạng kéo dài, sập dịch vụ theo vùng hoặc rate-limit theo cửa sổ thời gian). |
| Chấm bằng scorer so với đáp án có sẵn | Scorer đánh giá theo schema và bộ luật xác định trước thay vì trải nghiệm khách hàng thực tế, nên việc tối ưu `evidence_refs` và `resolution_actions` chỉ phản ánh mức khớp với rubric chứ chưa đo được mức độ hài lòng của người dùng cuối. |

## 5. Ghi nhận hỗ trợ

- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RULES.md`, `RUBRIC.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/scoring/scoring-policy-v2.json`.
- **Công cụ AI**: Sử dụng trợ lý AI lập trình để hỗ trợ thiết kế cấu trúc multi-agent trong `src/student_agent/workflow.py`, hoàn thiện `ARCHITECTURE.md` và tổng hợp số liệu thí nghiệm từ `results/runs.csv`, `outputs/` và `traces/trace.jsonl` vào báo cáo. Toàn bộ code, số đo và kết quả kiểm tra đều được chạy và xác minh trực tiếp trên máy cá nhân.
