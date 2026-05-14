# VoucherRx Knowledge Base

## 1. Services

### 1.1 Kubernetes Services

#### VoucherRx
- id: `VoucherRx`
- type: `kubernetes_service`
- apmServiceName: `voucherrx`
- role: wrapper over Voucherify; BFHL business logic (health coins, loyalty, usage limits); caching; rollback orchestration; audit tracking
- depends_on: [`Voucherify`, `MongoDB`, `Redis`, `AzureServiceBus`]

### 1.2 Infrastructure Services

#### MongoDB
- id: `MongoDB`
- type: `infra_service`
- role: primary data store
- database_name: `voucherrx`
- owns_collections: [`Payload`, `Summary`, `Event`, `Consultation-Redemption`, `Customer`, `Cache-Voucher`]
- consumed_by: [`VoucherRx`]

#### Redis
- id: `Redis`
- type: `infra_service`
- role: cache voucher and healthcoin response
- ttl_seconds:
  voucher: 28800
  healthcoin: 28800
- consumed_by: [`VoucherRx`]

#### AzureServiceBus
- id: `AzureServiceBus`
- type: `infra_service`
- role: delayed message queue
- queues:
  voucherrx_rollback:
    name: `voucherrx-rollback`
    delay_ms: 600000
    purpose: auto-rollback if Step 4 (confirm) not received within delay window

### 1.3 External API Services

#### Voucherify
- id: `Voucherify`
- type: `external_api`
- role: voucher/promotion platform; source of truth for vouchers, redemption state, campaigns
- auth: `APP_ID` + `SECRET_KEY` headers
- base_url_config: `config.VOUCHERIFY.BASE_URL`

---

## 2. Endpoints

### 2.1 VoucherRx Endpoints

#### EP-VR-01
- id: `EP-VR-01`
- type: `endpoint`
- service: `VoucherRx`
- method: POST
- path: `/api/health-pay/qualification/voucher`
- purpose: fetch eligible vouchers for a customer
- request_schema: `{ body: { service_type, payload }, headers: { x-user-detail, x-transaction-id } }`
- response_schema: `{ data, total, validation_id, best_offer, best_offer_display_name, cache_id }`

#### EP-VR-02
- id: `EP-VR-02`
- type: `endpoint`
- service: `VoucherRx`
- method: POST
- path: `/api/health-pay/presentation`
- purpose: validate voucher, calculate discount
- request_schema: `{ body: { mobile_number, total_amount, voucher_code?, voucher_validation_id?, healthcoins?, healthcoin_validation_id? } }`
- response_schema: `{ valid, total_amount, healthcoin, voucher, discount_amount, total_payable_amount }`

#### EP-VR-03
- id: `EP-VR-03`
- type: `endpoint`
- service: `VoucherRx`
- method: POST
- path: `/api/health-pay/redemption`
- purpose: redeem voucher and deduct health coins
- request_schema: `{ body: { payrx_order_id, mobile_number, total_amount, voucher_code?, voucher_validation_id?, healthcoins?, healthcoin_validation_id? } }`
- response_schema: `{ total_amount, healthcoin: { transaction_id, ... }, voucher: { redemption_id, ... }, discount_amount, net_payable_amount, response_id }`

#### EP-VR-04
- id: `EP-VR-04`
- type: `endpoint`
- service: `VoucherRx`
- method: PUT
- path: `/api/redeem/confirm/order/:order_id`
- purpose: finalize transaction
- request_schema: `{ params: { order_id }, body: { coins_to_refund? } }`
- response_schema: `{ confirm: true }`

#### EP-VR-05
- id: `EP-VR-05`
- type: `endpoint`
- service: `VoucherRx`
- method: PUT
- path: `/api/redeem/rollback/order/:order_id`
- purpose: reverse a redemption before confirm

#### EP-VR-06
- id: `EP-VR-06`
- type: `endpoint`
- service: `VoucherRx`
- method: PUT
- path: `/api/redeem/refund/order/:order_id`
- purpose: refund after SUCCESS

---

## 3. Journeys

### 3.1 J-01
- id: `J-01`
- type: `journey`
- name: voucher fetching and application
- description: customer-facing flow where an eligible voucher list is fetched for the customer and a chosen voucher is validated to preview the discount. No voucher is redeemed and no health coins are deducted in this journey; all state produced here (e.g. validation_id) is preparatory input for the redemption journey.
- endpoints: [`EP-VR-01`, `EP-VR-02`]
- data_flows: [`DF-01`]

#### DF-01
- id: `DF-01`
- type: `data_flow`
- journey: `J-01`
- field: `validation_id`
- produced_by: `EP-VR-01`
- produced_in: response body
- consumed_by: `EP-VR-02`
- consumed_in: request body
- consumed_as: `voucher_validation_id`

### 3.2 J-02
- id: `J-02`
- type: `journey`
- name: voucher redemption
- description: transaction-committing flow initiated after the customer proceeds to pay. The voucher is actually redeemed on Voucherify, health coins are deducted, and the order is finalized on success. This is the point of no return — state changes here require rollback or refund to reverse.
- endpoints: [`EP-VR-03`, `EP-VR-04`]

---

## 4. ELK Tracing

### 4.1 Indices

#### ELK-INDEX-APM
- id: `ELK-INDEX-APM`
- type: `elk_index`
- pattern: `*apm*`
- purpose: APM transactions and errors

#### ELK-INDEX-LOGS
- id: `ELK-INDEX-LOGS`
- type: `elk_index`
- pattern: `filebeat-*`
- purpose: container application logs
- required_filters:
  kubernetes.container.name:
    description: container name; varies per service
    value_for_voucherrx: `voucherrx`

### 4.2 Query Recipes

#### ELK-Q-TRANSACTION
- id: `ELK-Q-TRANSACTION`
- type: `elk_query_recipe`
- purpose: find APM transactions for VoucherRx
- index: `ELK-INDEX-APM`
- required_filters:
  processor.event: `transaction`
  service.name: `{VoucherRx.apmServiceName}`
- optional_filters:
  trace.id:
    when: trace_id is provided
    value: `{trace_id}`
  transaction.name:
    when: scoping to a specific endpoint
    value: `{endpoint.method} {endpoint.path}`
    references: endpoint entity (e.g. `EP-VR-01`)

#### ELK-Q-ERROR
- id: `ELK-Q-ERROR`
- type: `elk_query_recipe`
- purpose: find APM errors for VoucherRx
- index: `ELK-INDEX-APM`
- extends: `ELK-Q-TRANSACTION`
- required_filters:
  processor.event: `error`
- optional_filters:
  trace.id:
    when: trace_id is provided
    value: `{trace_id}`