"""Request bodies for the lot-authorization withdrawal and retrain workflow."""
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.contract import Parameters


_LOT_PATTERN = r"^[A-Za-z0-9._-]+$"


class WithdrawInput(BaseModel):
    # The withdrawal event may arrive under the domain's canonical ``lot`` name or
    # the equivalent batch identifiers used by downstream handover callers.
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    lot: str | None = Field(default=None, min_length=1, max_length=32, pattern=_LOT_PATTERN)
    lot_id: str | None = Field(default=None, max_length=64)
    batch_lot: str | None = Field(default=None, max_length=64)
    board_lot: str | None = Field(default=None, max_length=64)
    batch: str | None = Field(default=None, max_length=64)
    supplier: str | None = Field(default=None, min_length=1, max_length=32, pattern=_LOT_PATTERN)
    supplier_name: str | None = Field(default=None, max_length=32)
    reason: str | None = Field(default=None, max_length=600)
    note: str | None = Field(default=None, max_length=600)

    @model_validator(mode="after")
    def _resolve_identifiers(self):
        if not self.lot:
            self.lot = self.lot_id or self.batch_lot or self.board_lot or self.batch
        if not self.supplier:
            self.supplier = self.supplier_name
        if not self.reason and self.note:
            self.reason = self.note
        if not self.lot or not all(ch.isalnum() or ch in "._-" for ch in self.lot):
            raise ValueError("Board lot must match ^[A-Za-z0-9._-]+$.")
        return self


class PathWithdrawBody(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    supplier: str | None = Field(default=None, min_length=1, max_length=32, pattern=_LOT_PATTERN)
    supplier_name: str | None = Field(default=None, max_length=32)
    reason: str | None = Field(default=None, max_length=600)
    note: str | None = Field(default=None, max_length=600)

    @model_validator(mode="after")
    def _resolve(self):
        if not self.supplier and self.supplier_name:
            self.supplier = self.supplier_name
        if not self.reason and self.note:
            self.reason = self.note
        return self


class RetrainInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    parameters: Parameters | None = None
    components: int | None = Field(default=None, ge=1, le=3)
    reason: str | None = Field(default=None, max_length=600)

    def effective_parameters(self) -> Parameters | None:
        if self.parameters is not None:
            return self.parameters
        if self.components is not None:
            return Parameters(components=self.components)
        return None
