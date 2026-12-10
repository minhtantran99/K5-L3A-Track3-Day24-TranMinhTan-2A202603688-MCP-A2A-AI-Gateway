# Architecture Record · Day 24 · Track 3

Tài liệu mô tả kiến trúc hệ thống multi-agent điều tra khiếu nại thương mại điện tử cho bài Day 24 (L3A), sử dụng MCP Evidence Gateway và `ResilientGateway`.

## 1. System overview

Luồng xử lý một case từ `inputs/<case_id>.json` qua `solve_case()` trong `src/student_agent/workflow.py`:

```text
inputs/<case_id>.json
   │
   ▼
Coordinator (đọc case, phân loại intent bằng luật, lấy referenced_order_ids[0])
   │
   ├── task_assigned ──▶ Order Agent (get_order, get_order_items)
   │                        └── handoff (ORDER_FOUND / ORDER_NOT_FOUND)
   │
   ├── task_assigned ──▶ Specialist Agents (chỉ gọi miền liên quan):
   │                        ├── Refund Agent (get_refunds)
   │                        ├── Payment Agent (get_payments)
   │                        ├── Shipment Agent (get_shipment)
   │                        └── Policy Agent (get_policy)
   │                        └── handoff + evidence_refs
   │
   └── task_assigned ──▶ Verifier (không gọi tool; kiểm tra invariant)
                            └── verification_completed (PASS / downgrade)
                                 │
                                 ▼
                    outputs/<case_id>.json + traces/trace.jsonl
```

Mọi lời gọi dữ liệu đi qua `ResilientGateway` (`resilience.py`) tới `day24 mock-server` qua MCP/HTTP (`MCP_API_KEY`). CLI ghi `case_received` ở đầu và `case_finalized` ở cuối mỗi case.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff | Quyền gọi tool |
| --- | --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân loại sơ bộ intent bằng từ khóa (`_classify_claim_intent`), giao việc theo trình tự, tổng hợp kết quả và `data_conflicts` | `task_assigned` tới từng specialist và `verifier`, tổng hợp output nháp | Không gọi MCP tool |
| `order-agent` | `case_id`, `order_id` | Tra cứu đơn hàng và danh sách item, tổng tiền hàng + phí ship, `shipping_limit_date` muộn nhất | `ORDER_FOUND` hoặc `ORDER_NOT_FOUND` (nếu `found=false` trả `insufficient_evidence`) | `get_order`, `get_order_items` |
| `refund-agent` | `case_id`, `order_id` | Kiểm tra trạng thái hoàn tiền (`pending`, `failed`) và hạn xử lý | `REFUND_FAILED_FOUND`, `REFUND_PENDING_FOUND`, `NO_ACTIVE_REFUND` | `get_refunds` |
| `payment-agent` | `case_id`, `order_id`, `items_total` | Kiểm tra các lần capture, phát hiện trùng `(authorization_id, payment_value)`, thu thừa so với `items_total`, hoặc trả nhiều phần hợp lệ | `CANCELED_ORDER_PAID`, `UNAVAILABLE_ORDER_PAID`, `DUPLICATE_CAPTURE_FOUND`, `PAYMENT_OVERCHARGE_FOUND`, `VALID_SPLIT_PAYMENT`, `NO_PAYMENT_ANOMALY` | `get_payments` |
| `shipment-agent` | `case_id`, `order_id`, `order_data`, `latest_shipping_limit` | Kiểm tra giao hàng, phát hiện xung đột `delivered_at` giữa `order` và `shipment`, so ngày giao theo ngày lịch và mốc bàn giao theo datetime | `SHIPMENT_NOT_FOUND`, `DELIVERY_DATES_MISSING`, `LATE_DELIVERY_SELLER`, `LATE_DELIVERY_LOGISTICS`, `DELIVERED_ON_TIME` | `get_shipment` |
| `policy-agent` | `case_id`, `topic` | Truy vấn chính sách nghiệp vụ (`refund`, `late_delivery`, `refund_sla`, `payments`, `data_sources`) và emit `policy_decided` | `POLICY_<TOPIC>_APPLIED` | `get_policy` |
| `verifier` | `draft` output, `valid_refs` | Kiểm tra toàn bộ invariant trước khi chốt; hạ cấp về `needs_investigation` nếu phát hiện mâu thuẫn | `verification_completed` (`PASS` hoặc mã lỗi invariant) | Không gọi MCP tool |

Nguyên tắc phân quyền: mỗi agent chỉ được gọi đúng tool thuộc miền của mình; `coordinator` và `verifier` không gọi MCP tool.

## 3. Giao tiếp giữa các agent

- **Correlation**: mọi sự kiện và lời gọi MCP gắn chặt với `case["case_id"]`. `order_id` lấy từ `case["referenced_order_ids"][0]` thay vì parse tự do từ `customer_message` để tránh lỗi `outside the scope of case`.
- **Message envelope & trace**: `coordinator` giao việc bằng `trace.emit(event_type="task_assigned", actor="coordinator", target=<agent>, decision_code=<CODE>)`. Agent chuyên trách xử lý xong trả kết quả về `coordinator` kèm `trace.emit(event_type="handoff", actor=<agent>, target="coordinator", decision_code=<CODE>)`.
- **Điều kiện handoff & tránh vòng lặp**: luồng điều phối là đồ thị có hướng không chu trình (DAG): `order-agent` → (`refund-agent` / `payment-agent` / `shipment-agent`) → `policy-agent` → `verifier`. Không có vòng lặp gọi lại giữa các specialist.
- **Timeout**: mỗi lời gọi MCP chịu `call_timeout = 60.0` giây trong `RetryPolicy` (`resilience.py`).
- **Bảo mật trace**: chỉ ghi `event_type`, `actor`, `target`, `decision_code`, `tool_name`, `evidence_refs`; tuyệt đối không ghi nội dung tin nhắn khách hàng hay suy luận nội bộ.

## 4. Evidence lifecycle

1. **Validate response**: `mcp_gateway.py` kiểm tra mọi phản hồi từ MCP server theo schema `contracts/schemas/mcp-evidence-response-v1.schema.json`.
2. **Idempotency & scope**: `ResilientGateway` tính `idempotency_key(case_id, tool_name, arguments)` bằng SHA-256. Kết quả được cache theo `case_id` và xóa sạch qua `gateway.forget_case(case_id)` khi kết thúc case nên evidence không bao giờ bị dùng chéo giữa các case.
3. **Trace linkage**: ngay khi một agent nhận và sử dụng evidence, `consumed()` lưu `evidence_ref` vào `valid_refs` (tập ref hợp lệ của case) và `used_refs`, đồng thời emit `tool_result_consumed` với `evidence_refs=[ref]`.
4. **Output mapping**: `output["evidence_refs"]` chỉ chứa các ref duy nhất trong `used_refs` (tối đa 30 ref) thực sự dùng để suy luận kết luận; bằng chứng `found=false` vẫn được trích dẫn khi kết luận `insufficient_evidence`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (`503 service unavailable, try again`) | Có: tối đa 3 lần (`max_attempts=3`), exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter (`±25%`), `call_timeout=60s` (`resilience.py`) | Hết 3 lần thử thì `GatewayError(transient)` nổi lên CLI; `fallback.py` ghi `insufficient_evidence` (`confidence=0.2`, `0.0 BRL`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (`404` / `not found`) | Không: `PERMANENT_KINDS` cache âm theo `idempotency_key` | Nếu entity trả `data.found=false`, `order-agent` hoặc `shipment-agent` kết luận `insufficient_evidence` kèm ref bằng chứng vắng mặt; nếu tool lỗi `not_found`, CLI fallback | `ORDER_NOT_FOUND` / `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không (`ErrorKind.INVALID_RESPONSE`) | Không dùng dữ liệu sai contract; CLI fallback `insufficient_evidence` | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Hiện cấu hình rules-only (`LLM_PROVIDER=` trống); nếu bật LLM luôn có rule fallback `_classify_claim_intent` | Không trace prompt; chỉ dùng rule fallback |
| Source conflict (`order.delivered_at != shipment.delivered_at`) | Không (dữ liệu hợp lệ nhưng lệch nguồn) | `shipment-agent` gọi `policy-agent` với `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn chuẩn và ghi nhận vào `data_conflicts` | `policy_decided` (`SHIPMENT_AUTHORITATIVE_DELIVERY_DATE`) |
| Invalid specialist result / invariant fail | Không | `verifier` phát hiện sai lệch tổng tiền hoàn, `no_action` có tiền hoàn, thiếu `evidence_refs` hoặc confidence ngoài `[0, 1]`, hạ cấp về `needs_investigation` (`confidence=0.25`, `0.0 BRL`) | `verification_completed` với mã lỗi (ví dụ `REFUND_TOTAL_MISMATCH`) |

Kiểm thử offline trước khi chạy thật: `day24 simulate` và `pytest -q`.

## 6. Verification invariants

Trước khi finalize, `verifier` (`_verify_output` trong `workflow.py`) kiểm tra 6 bất biến:

1. **Money totals**: `abs(sum(refund_lines[].amount_brl) - recommended_refund_brl) <= 0.01`.
2. **Status / refund consistency**: nếu `case_status == "no_action"` thì `recommended_refund_brl == 0.0`.
3. **Action consistency**: nếu `case_status == "action_required"` thì `resolution_actions` không được rỗng.
4. **Insufficient evidence consistency**: nếu `primary_issue == "insufficient_evidence"` thì `confidence <= 0.35`, `recommended_refund_brl == 0.0`, và `case_status == "needs_investigation"`.
5. **Confidence bounds**: `0.0 <= confidence <= 1.0`.
6. **Evidence ownership & claim linkage**: `output["evidence_refs"]` không rỗng và mọi ref đều phải thuộc `valid_refs` đã nhận từ `gateway` trong chính `case_id` đó (và đã emit `tool_result_consumed`).

## 7. Reproducibility

- **Chế độ suy luận**: Rules-only (`LLM_PROVIDER=` để trống trong `.env`), không phụ thuộc model LLM ngoài; kết quả hoàn toàn tất định trên cùng dữ liệu.
- **Dependency pinning**: `pyproject.toml` (`python>=3.11`, `httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`, `pytest>=8.4,<9`).
- **Concurrency & retry**: các case chạy tuần tự trong `cli.py`; `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, call_timeout=60.0)`.
- **Lệnh chạy chuẩn**:
  - `day24 mock-server` (hoặc thêm `--fault-rate 0.05` / `0.2` cho thí nghiệm)
  - `day24 run --note "<note>"`
  - `day24 validate`
  - `day24 package`
  - `day24 verify --mssv 2A202603688`
- **Bảo mật**: `.env` chứa `MCP_API_KEY` không bao giờ được commit (được chặn bởi `.gitignore`).
