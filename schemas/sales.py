from datetime import date
from decimal import Decimal
from schemas.money import Money

from pydantic import BaseModel, Field
from schemas.accounts import SettlementAccountInput


class SalesOrderItemInput(BaseModel):
    product_id: int
    quantity: Decimal = Field(..., gt=0, decimal_places=4)
    unit_price: Money = Field(..., ge=0)
    packaging_config_id: int | None = None
    remark: str | None = Field(default=None, max_length=255)
    price_change_remark: str | None = Field(default=None, max_length=255)


class SalesOrderDraftItemInput(BaseModel):
    """草稿允许商品行尚未填写完整，完整性在提交时统一校验。"""
    product_id: int | None = None
    quantity: Decimal | None = None
    unit_price: Money | None = None
    packaging_config_id: int | None = None
    remark: str | None = Field(default=None, max_length=255)
    price_change_remark: str | None = Field(default=None, max_length=255)


class SalesOrderDraftPayload(BaseModel):
    update_customer_address: bool = False
    customer_address_before: str | None = Field(default=None, max_length=255)
    customer_id: int | None = None
    receipt_account_id: int | None = None
    operator_user_id: int | None = None
    consignee: str | None = Field(default=None, max_length=100)
    consignee_phone: str | None = Field(default=None, max_length=30)
    delivery_address: str | None = Field(default=None, max_length=255)
    payment_type: str | None = Field(default=None, max_length=50)
    order_type: str | None = Field(default="normal", max_length=30)
    account_set: str | None = Field(default=None, pattern="^(尿素|试剂|排水)?$")
    expected_delivery_date: date | None = None
    deposit_amount: Money | None = 0
    transport_fee: Money | None = 0
    order_remark: str | None = None
    items: list[SalesOrderDraftItemInput] = Field(default_factory=list)


class SalesOrderCreate(BaseModel):
    update_customer_address: bool = False
    customer_address_before: str | None = Field(default=None, max_length=255)
    customer_id: int
    receipt_account_id: int | None = None
    operator_user_id: int | None = None
    consignee: str = Field(..., max_length=100)
    consignee_phone: str = Field(..., max_length=30)
    delivery_address: str = Field(..., max_length=255)
    payment_type: str = Field(..., max_length=50)
    order_type: str = Field(default="normal", max_length=30)
    account_set: str = Field(..., pattern="^(尿素|试剂|排水)$")
    expected_delivery_date: date | None = None
    deposit_amount: Money = 0
    transport_fee: Money = 0
    order_remark: str | None = None
    items: list[SalesOrderItemInput]


class SalesOrderUpdate(BaseModel):
    update_customer_address: bool = False
    customer_address_before: str | None = Field(default=None, max_length=255)
    customer_id: int
    receipt_account_id: int | None = None
    operator_user_id: int | None = None
    consignee: str = Field(..., max_length=100)
    consignee_phone: str = Field(..., max_length=30)
    delivery_address: str = Field(..., max_length=255)
    payment_type: str = Field(..., max_length=50)
    order_type: str = Field(default="normal", max_length=30)
    account_set: str = Field(..., pattern="^(尿素|试剂|排水)$")
    expected_delivery_date: date | None = None
    deposit_amount: Money = 0
    transport_fee: Money = 0
    order_remark: str | None = None
    items: list[SalesOrderItemInput]


class SalesOrderFinanceEditRequest(SalesOrderUpdate):
    edit_note: str | None = Field(default=None, max_length=1000)


class SalesApprovalRequest(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    voucher_amount: Money = 0
    actual_amount: Money = 0
    convert_to_receivable: bool = False
    note: str | None = None


class SalesReturnItemInput(BaseModel):
    sales_order_item_id: int
    quantity: Decimal = Field(..., gt=0)


class SalesReturnCreate(BaseModel):
    sales_order_id: int
    return_type: str = Field(default="return", pattern="^(return|exchange)$")
    reason: str
    refund_amount: Money = 0
    requires_reinspection: bool = False
    items: list[SalesReturnItemInput]


class SalesReturnApprovalRequest(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    note: str | None = None


class QueueActionRequest(BaseModel):
    action: str = Field(..., pattern="^(placed|shipped)$")


class SalesBatchInput(BaseModel):
    batch_no: str | None = Field(None, max_length=80)
    quantity: Decimal = Field(..., gt=0, decimal_places=4)


class PlacementItemInput(BaseModel):
    batches: list[SalesBatchInput] = Field(default_factory=list)
    sales_order_item_id: int
    placed_quantity: Decimal = Field(..., ge=0, decimal_places=4)


class PlacementActionRequest(BaseModel):
    idempotency_key: str | None = Field(None, min_length=8, max_length=80)
    action: str = Field(..., pattern="^placed$")
    items: list[PlacementItemInput]
    # 扫码作业必须整单成功或整单失败；普通页面仍可按原流程分批置货。
    atomic: bool = False


class SalesShipmentItemInput(BaseModel):
    batches: list[SalesBatchInput] = Field(default_factory=list)
    batch_no: str | None = Field(None, max_length=80)
    sales_order_item_id: int
    shipped_quantity: Decimal = Field(..., ge=0, decimal_places=4)


class SalesShipmentRequest(BaseModel):
    idempotency_key: str | None = Field(None, min_length=8, max_length=80)
    items: list[SalesShipmentItemInput]
    remark: str | None = None
    force: bool = False


class SalesSettlementCollectRequest(BaseModel):
    sales_order_id: int
    amount: Money = Field(..., gt=0)
    stage: str = Field(..., pattern="^(deposit|balance)$")
    remark: str | None = None


class SalesOrderSubmitRequest(BaseModel):
    """提交客户订单审批。可指定处理该单的财务人员，不指定则向全体财务开放。"""

    assigned_finance_user_id: int | None = Field(default=None, description="指定财务处理人(不指定则通知全部财务)")
    update_customer_address: bool = False
    customer_address_before: str | None = Field(default=None, max_length=255)


class SalesReceiptRequestCreate(SettlementAccountInput):
    sales_order_id: int
    requested_amount: Money = Field(..., gt=0)
    payment_stage: str = Field(..., pattern="^(deposit|balance|cod_full|pre_shipment_full|installment)$")
    installment_total: int | None = Field(default=None, ge=1, le=24)
    installment_index: int | None = Field(default=None, ge=1, le=24)
    remark: str | None = None
    assigned_finance_user_id: int | None = Field(default=None, description="指定财务处理人(不指定则轮询分配)")


class SalesMergedReceiptRequestItem(BaseModel):
    sales_order_id: int
    requested_amount: Money = Field(..., gt=0)


class SalesMergedReceiptRequestCreate(SettlementAccountInput):
    customer_id: int | None = None
    payment_stage: str = Field(..., pattern="^(deposit|balance|cod_full|pre_shipment_full|installment|mixed)$")
    installment_total: int | None = Field(default=None, ge=1, le=24)
    installment_index: int | None = Field(default=None, ge=1, le=24)
    remark: str | None = None
    items: list[SalesMergedReceiptRequestItem]
    # 合并收款同样是财务事务,与单笔收款申请一致需选择处理财务
    assigned_finance_user_id: int | None = Field(default=None, description="指定处理该收款申请的财务(不指定则自动分配)")


class SalesReceiptApprovalRequest(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    actual_amount: Money = Field(..., gt=0)
    approval_remark: str | None = None
    payment_type: str | None = None


class SalesOrderCompleteConfirm(BaseModel):
    completion_remark: str | None = None


class SalesPriceApprovalRequest(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    note: str | None = Field(default=None, max_length=1000)


class SalesFinanceEditConfirmRequest(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
