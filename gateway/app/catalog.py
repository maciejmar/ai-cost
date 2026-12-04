"""
Katalog dostawców i modeli + routing.

  resolve_plan(model, strategy, messages, tools, billing) → RoutingPlan
    kandydaci uporządkowani pasami: subskrypcja → klucze API (premium i tanie) → darmowe;
    w obrębie pasa wg dopasowania poziomu modelu (tier) do zadania.
    model konkretny  → on pierwszy, potem kandydaci strategii jego poziomu
    model "auto" / brak → strategia (nagłówek albo domyślna aplikacji);
                          "auto" ocenia złożoność promptu
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from .config import get_settings

STRATEGIES = ("auto", "cheap", "smart", "fast")
AUTO_MODEL_NAMES = {"", "auto", "gateway-auto", "aigateway-x"}

# Pasy w kolejności użycia. api i cheap to te same klucze API z osobnymi limitami tokenów.
LANES = ("subscription", "api", "cheap", "free")
_LANE_RANK = {"subscription": 0, "api": 1, "cheap": 1, "free": 2}
MODEL_CLASSES = ("premium", "cheap", "free")
TIERS = ("smart", "balanced", "cheap")
BILLING = ("subscription", "api")
# Dostawcy z adresem z ustawień i kluczem z env — bez wpisu w dashboardzie
ENV_PROVIDERS = {"litellm"}


@dataclass(frozen=True)
class ProviderSpec:
    name:               str
    label:              str
    protocol:           str                 # openai | anthropic
    base_url:           str | None = None
    rate_limit_headers: bool = True
    default_billing:    str = "api"


@dataclass(frozen=True)
class ModelSpec:
    name:           str
    provider:       str
    upstream_model: str
    cost_class:     str = "premium"         # premium | cheap | free
    tier:           str = "balanced"        # smart | balanced | cheap
    drop_params:    tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    spec: ModelSpec
    lane: str

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def provider(self) -> str:
        return self.spec.provider


@dataclass
class Catalog:
    providers:           dict[str, ProviderSpec]
    models:              dict[str, ModelSpec]
    aliases:             dict[str, str]
    strategies:          dict[str, list[str]]
    default_model:       str | None
    smart_threshold:     float
    balanced_threshold:  float
    soft_limit_strategy: str


@dataclass
class RoutingPlan:
    candidates:  list[Candidate]
    strategy:    str                    # faktycznie użyta strategia
    requested:   str | None
    complexity:  float | None = None
    reasons:     list[str] = field(default_factory=list)


@lru_cache
def get_catalog() -> Catalog:
    raw = yaml.safe_load(get_settings().gateway_routing_path.read_text(encoding="utf-8"))
    providers = {
        name: ProviderSpec(
            name=name,
            label=p.get("label", name),
            protocol=p["protocol"],
            base_url=p.get("base_url"),
            rate_limit_headers=p.get("rate_limit_headers", True),
            default_billing=p.get("default_billing", "api"),
        )
        for name, p in raw["providers"].items()
    }
    models = {
        name: ModelSpec(
            name=name,
            provider=m["provider"],
            upstream_model=m.get("upstream_model", name),
            cost_class=m.get("class", "premium"),
            tier=m.get("tier", "balanced"),
            drop_params=tuple(m.get("drop_params", [])),
        )
        for name, m in raw["models"].items()
    }
    for m in models.values():
        if m.provider not in providers:
            raise ValueError(f"routing.yml: model {m.name} uses unknown provider {m.provider}")
        if m.cost_class not in MODEL_CLASSES or m.tier not in TIERS:
            raise ValueError(f"routing.yml: model {m.name} needs class in {MODEL_CLASSES} and tier in {TIERS}")
    auto = raw.get("auto", {})
    default_model = raw.get("default_model")
    if default_model is not None and default_model not in models:
        raise ValueError(f"Unknown default model: {default_model}")
    return Catalog(
        providers=providers,
        models=models,
        aliases=raw.get("aliases") or {},
        strategies=raw["strategies"],
        default_model=default_model,
        smart_threshold=float(auto.get("smart_threshold", 0.6)),
        balanced_threshold=float(auto.get("balanced_threshold", 0.3)),
        soft_limit_strategy=raw.get("soft_limit_strategy", "cheap"),
    )


def lane_of(spec: ModelSpec, billing: str | None) -> str:
    """Pas modelu: darmowy model zawsze free; klucz-subskrypcja → subscription; reszta wg klasy."""
    if spec.cost_class == "free":
        return "free"
    if billing == "subscription":
        return "subscription"
    return "api" if spec.cost_class == "premium" else "cheap"


def order_candidates(
    strategy: str, billing: dict[str, str] | None = None, prefer: str | None = None,
) -> list[Candidate]:
    """Wszystkie modele w kolejności: pas → model preferowany (default_model) →
    dopasowanie poziomu do zadania → kolejność w routing.yml."""
    cat = get_catalog()
    tier_order = cat.strategies[strategy]
    billing = billing or {}
    index = {name: i for i, name in enumerate(cat.models)}

    def key(c: Candidate) -> tuple:
        tier_rank = tier_order.index(c.spec.tier) if c.spec.tier in tier_order else len(tier_order)
        # Przy tym samym poziomie premium przed tanim — tani dopiero, gdy premium się wyczerpie
        class_rank = 0 if c.lane == "api" else 1
        return (_LANE_RANK[c.lane], c.name != prefer, tier_rank, class_rank, index[c.name])

    candidates = [Candidate(m, lane_of(m, billing.get(m.provider))) for m in cat.models.values()]
    return sorted(candidates, key=key)


# ─── Ocena złożoności ─────────────────────────────────────────────────────

_COMPLEX = re.compile(
    r"\b(analy[sz]e|architect\w*|design|prove|proof|debug|refactor\w*|optimi[sz]e|"
    r"step[- ]by[- ]step|reason\w*|trade-?offs?|compare|evaluate|strategy|plan|why|"
    r"przeanalizuj|analiz\w*|zaprojektuj|projekt\w*|udowodnij|zdebuguj|refaktor\w*|"
    r"zoptymalizuj|krok po kroku|porównaj|oceń|dlaczego|strategi\w*)\b",
    re.IGNORECASE,
)
_SIMPLE = re.compile(
    r"\b(extract|format|convert|translate|summari[sz]e|classify|rewrite|list|"
    r"fix typos?|tag|label|json|csv|"
    r"wyodrębnij|wyciągnij|sformatuj|przekonwertuj|przetłumacz|streść|podsumuj|"
    r"sklasyfikuj|przepisz|popraw literówki)\b",
    re.IGNORECASE,
)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def score_complexity(
    messages: list[dict],
    tools:    list | None = None,
    response_format: dict | None = None,
) -> tuple[float, list[str]]:
    """Heurystyka 0–1. Tanio i deterministycznie — bez dodatkowego wywołania LLM."""
    reasons: list[str] = []
    score = 0.2

    all_text = " ".join(_text_of(m.get("content")) for m in messages)
    last_user = next(
        (_text_of(m.get("content")) for m in reversed(messages) if m.get("role") == "user"),
        "",
    )

    # Długość kontekstu: 0 przy ~500 znakach, +0.3 przy ~50k
    length_bonus = min(max(math.log10(max(len(all_text), 1) / 500) * 0.15, 0), 0.3)
    if length_bonus > 0.05:
        reasons.append(f"long context (+{length_bonus:.2f})")
    score += length_bonus

    complex_hits = len(set(m.lower() for m in _COMPLEX.findall(last_user)))
    if complex_hits:
        bonus = min(complex_hits * 0.12, 0.4)
        reasons.append(f"reasoning keywords x{complex_hits} (+{bonus:.2f})")
        score += bonus

    simple_hits = len(set(m.lower() for m in _SIMPLE.findall(last_user)))
    if simple_hits:
        malus = min(simple_hits * 0.1, 0.3)
        reasons.append(f"simple-task keywords x{simple_hits} (-{malus:.2f})")
        score -= malus

    if "```" in last_user:
        reasons.append("code block (+0.15)")
        score += 0.15

    if tools:
        reasons.append("tool use (+0.15)")
        score += 0.15

    if len(messages) > 10:
        reasons.append("long conversation (+0.10)")
        score += 0.1

    if response_format and response_format.get("type") in ("json_object", "json_schema"):
        reasons.append("structured output (-0.05)")
        score -= 0.05

    return round(min(max(score, 0.0), 1.0), 3), reasons


# ─── Plan routingu ────────────────────────────────────────────────────────

def resolve_plan(
    *,
    model:           str | None,
    strategy:        str | None,
    messages:        list[dict],
    tools:           list | None = None,
    response_format: dict | None = None,
    force_strategy:  str | None = None,
    billing:         dict[str, str] | None = None,
) -> RoutingPlan:
    cat = get_catalog()
    requested = model
    model = cat.aliases.get(model, model) if model else model
    auto_request = not model or model in AUTO_MODEL_NAMES

    # Konkretny model → on pierwszy, potem fallback wg strategii jego poziomu (chyba że wymuszono tańszą)
    if model and model not in AUTO_MODEL_NAMES and not force_strategy:
        spec = cat.models.get(model)
        if spec is None:
            raise KeyError(model)
        first = Candidate(spec, lane_of(spec, (billing or {}).get(spec.provider)))
        rest = [c for c in order_candidates(spec.tier, billing) if c.name != spec.name]
        return RoutingPlan(candidates=[first, *rest], strategy="explicit", requested=requested)

    tier = force_strategy or strategy or "auto"
    complexity = None
    reasons: list[str] = []
    if force_strategy:
        reasons.append(f"soft quota exceeded → {force_strategy}")

    if tier == "auto":
        complexity, reasons = score_complexity(messages, tools, response_format)
        if complexity >= cat.smart_threshold:
            tier = "smart"
        elif complexity >= cat.balanced_threshold:
            tier = "balanced"
        else:
            tier = "cheap"

    if tier not in cat.strategies:
        raise ValueError(f"Unknown strategy: {tier}")
    # default_model idzie pierwszy w swoim pasie — subskrypcja nadal ma pierwszeństwo przed kluczami API
    prefer = cat.default_model if auto_request and not force_strategy else None
    return RoutingPlan(
        candidates=order_candidates(tier, billing, prefer),
        strategy=tier,
        requested=requested,
        complexity=complexity,
        reasons=reasons,
    )
