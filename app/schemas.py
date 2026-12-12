from pydantic import BaseModel, ConfigDict, Field, SecretStr
from typing import Dict, Any, List, Optional

class PredictionInput(BaseModel):
    """
    Generic feature dictionary to accept varying column schemas 
    for any tabular dataset.
    """
    model_config = ConfigDict(extra='allow')
    
class PredictionRequest(BaseModel):
    data: List[PredictionInput]
    request_ids: Optional[List[str]] = None

class PredictionResponse(BaseModel):
    predictions: List[Any]
    request_ids: List[str]
    message: str = "Success"
    model_id: Optional[str] = None
    version_id: Optional[str] = None

class ExplainResponse(BaseModel):
    explainability: List[Dict[str, Any]]
    message: str = "Success"

class FeedbackRequest(BaseModel):
    request_ids: List[str]
    truths: List[Any]


# ── Decision engine ──────────────────────────────────────────────────────────

_MONEY = dict(ge=0, le=1e12, allow_inf_nan=False)


class DecisionParams(BaseModel):
    """Business outcome values for a binary model; all amounts are positive magnitudes."""
    job_id: str = Field(min_length=1, max_length=64)
    event_class: str = Field(min_length=1, max_length=256,
                             description="Label of the outcome to catch, e.g. '1' for default.")
    value_tp: float = Field(0.0, **_MONEY, description="Gain when a real event is flagged.")
    value_tn: float = Field(0.0, **_MONEY, description="Gain when a non-event is passed.")
    cost_fp: float = Field(0.0, **_MONEY, description="Loss when a non-event is flagged.")
    cost_fn: float = Field(0.0, **_MONEY, description="Loss when a real event is passed.")
    volume: float = Field(1000.0, gt=0, le=1e12, allow_inf_nan=False,
                          description="Cases per period, e.g. applications per month.")


class ApplyPolicyRequest(DecisionParams):
    threshold: float = Field(ge=0, le=1, allow_inf_nan=False)


class DecisionItem(BaseModel):
    request_id: str
    event_probability: float
    decision: str  # "act" | "pass"


class DecideResponse(BaseModel):
    decisions: List[DecisionItem]
    event_class: str
    threshold: float
    message: str = "Success"


# ── Models, versions, keys ───────────────────────────────────────────────────
class ActivateRequest(BaseModel):
    version_id: str = Field(min_length=1, max_length=64)


class CreateKeyRequest(BaseModel):
    name: str = Field(default="API key", min_length=1, max_length=80)


class PgConnectionModel(BaseModel):
    """Database credentials for one request only. Never stored or logged."""
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    user: str = Field(min_length=1, max_length=128)
    password: SecretStr = SecretStr("")
    sslmode: str = "require"


class PgImportRequest(BaseModel):
    connection: PgConnectionModel
    table_schema: str = Field(min_length=1, max_length=128)
    table: str = Field(min_length=1, max_length=128)
    columns: Optional[List[str]] = Field(default=None, max_length=500)
