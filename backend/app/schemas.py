from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field


class WatchlistRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)


class ManualPositionRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    quantity: int = Field(gt=0)
    entry_price: float = Field(gt=0, allow_inf_nan=False)
    stop_loss: float = Field(gt=0, allow_inf_nan=False)
    target_price: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    opened_on: date
    manual_recorded: bool


class ManualCloseRequest(BaseModel):
    exit_price: float = Field(gt=0, allow_inf_nan=False)
    closed_on: date
    manual_confirmation: bool


class PaperTradeRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    quantity: int = Field(gt=0)
    entry_price: float = Field(gt=0, allow_inf_nan=False)
    stop_loss: float = Field(gt=0, allow_inf_nan=False)
    target_price: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    opened_on: date
    simulation_confirmation: bool


class PaperTradeCloseRequest(BaseModel):
    exit_price: float = Field(gt=0, allow_inf_nan=False)
    closed_on: date
    simulation_confirmation: bool


class TelegramAlertRequest(BaseModel):
    manual_confirmation: bool


class KiteHistoricalRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    interval: Literal["day", "minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute"] = "day"
    start_date: date
    end_date: date


class KiteStreamRequest(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=3000)


class SwingUniverseRequest(BaseModel):
    universe_id: Literal["NIFTY50", "NIFTY100", "NIFTY500"]
