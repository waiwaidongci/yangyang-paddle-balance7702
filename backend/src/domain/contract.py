"""Input contract for 皮艇桨叶配平复核."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-paddle-balance'
TITLE = '皮艇桨叶配平复核'
METHOD = '最小协方差行列式异常检测'
TEAM = '南汊水上器材工作室'
WORKFLOW = '将左右桨叶质量差、静置弯曲差及转动配重合并复核，单轴合格的桨也可能在组合上偏离常见配平关系。'
DOWNSTREAM = '向复秤工位交接稳健协方差、主偏差方向与拟退回复检桨号。'
RESOURCE = 'paddle-checks'
SAMPLE_FILE = 'paddle-trim-H5.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'robust_distance'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    mass_asym_g: float = Field(ge=-70, le=70)
    flex_asym_mm: float = Field(ge=-40, le=40)
    trim_moment_ncm: float = Field(ge=-80, le=80)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    confidence: float = Field(0.975, ge=0.85, le=0.995)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
