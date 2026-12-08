from __future__ import annotations

import hashlib
from pathlib import Path

from sqlmodel import Session, col, select

from app.models.entities import PromptTemplate

PROMPT_TYPES = (
    "generate",
    "test_points",
    "review",
    "optimize",
    "requirement_optimize",
    "platform_example_render",
    "data_description_parse",
)

# `generate` supports per-task template selection.  Every other type must
# keep exactly one active row so prompt resolution is deterministic.
MULTI_ACTIVE_PROMPT_TYPES = frozenset({"generate"})
USER_MANAGEABLE_PROMPT_TYPES = frozenset({"generate"})
ADMIN_ONLY_PROMPT_TYPES = frozenset(PROMPT_TYPES) - USER_MANAGEABLE_PROMPT_TYPES
PROMPT_VISIBILITIES = frozenset({"system", "shared", "private"})
PROMPT_CATEGORIES = frozenset({"functional", "non_functional"})
DEFAULT_GENERATE_PROMPT_CATEGORY = "functional"

DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parents[1] / "default_prompts"

DEFAULT_PROMPT_NAMES: dict[str, str] = {
    "generate": "功能测试场景生成",
    "test_points": "测试点拆解",
    "review": "测试场景评审",
    "optimize": "提示词自动优化",
    "requirement_optimize": "智能需求分析优化",
    "platform_example_render": "平台用例产物渲染",
    "data_description_parse": "测试数据说明解析",
}

# Additional bundled system templates that coexist alongside the primary bundled
# template for multi-active prompt types (currently `generate`).
# Format: (type, name, filename, category)
EXTRA_BUNDLED_PROMPTS: tuple[tuple[str, str, str, str | None], ...] = (
    ("generate", "非功能测试场景生成", "generate_nfr.md", "non_functional"),
)
_LEGACY_EXTRA_PROMPT_ALIASES: dict[str, frozenset[str]] = {
    "非功能测试场景生成": frozenset({"default_generate_nfr"}),
}
EXTRA_BUNDLED_PROMPT_NAMES = frozenset(
    name
    for _, tpl_name, _, _ in EXTRA_BUNDLED_PROMPTS
    for name in (tpl_name, *_LEGACY_EXTRA_PROMPT_ALIASES.get(tpl_name, ()))
)


def default_prompt_name(ptype: str) -> str:
    return DEFAULT_PROMPT_NAMES.get(ptype, f"default_{ptype}")


def _bundled_primary_names(ptype: str) -> frozenset[str]:
    return frozenset({default_prompt_name(ptype), f"default_{ptype}"})

# Bump this only when the bundled prompt contract changes. Recognized v1 hashes
# let existing installations upgrade without replacing a user-created prompt.
BUNDLED_PROMPT_VERSION = 16
_LEGACY_DEFAULT_HASHES: dict[str, frozenset[str]] = {
    "generate": frozenset(
        {
            "06e195415664f40e05100de9058f6e43858286771ad687dbe9154df6e3dd7f6f",
            "167b82bf890c61ada53f09f2ee922d5288956afe605e79c156307b5b9f1ba3c0",
            "eabd30ec9639b5d445ad766c1161e24b583625c0c50841214694475251d9eb22",
            "3667be45f73772fd22cf07b360087136c48f3bfc829b2b5c8b99e788c6a9077a",
            "4783ee7706ff2abfbd70f3f63f238f26e071763ba43f29e158a67585d556eb48",
            "6f418c2f85a6b4acac39ff6a9ef2626363adcdb8e1cdc2f4df85fc660bb991b9",
        }
    ),
    "review": frozenset(
        {
            "3081b648c1625d6c9645f2fd9648c49cff262dbeb3928d60c7418185e13ab473",
            "d0880132a4281dbfc3f2b8e5b0e9e25fac0f9ccbf2a367175f926ba5498fb74b",
            "e27f9ec05a49ed093dc64b875496a9db8fd7771cd8bdbb5db9fcc5de8496f541",
            "8eaa49b48bc43e3eae26545cb7d86340c4eb0d031e8b94997b0d6f6864788c3e",
            "558d12eca72745594386a94edcd769a86e97b07fac6f4058322ce35b3775dfad",
            "64a81c9eef68b793444ead406796dd20e04632ed714f8c549e5542ec62ff9fbc",
        }
    ),
    "test_points": frozenset(
        {
            "109697d4cf72d2390c16b802abcc5c157777910f0594264497e162d4c66f4ba3",
            "1928614b861d05739d8e20efbec54de40fc85d0f8b40c5fcff8ab4327ee14fa0",
            "3a320cb1ce99d2a465d7beb73387db627c2f9d4a7d488cfedc7c9f9a6cbd1b70",
            "ea414aa913f859c36ce131650fb5e6e3fc2c02af503955050a4dd5f33129be0f",
        }
    ),
    "optimize": frozenset(
        {
            "ac8acfdc68fa6e00979b853dfcd33214892912444e629d9afbba0289e3d8a66b",
            "161d4dfe7adffa4d3a99ce23264b806f1c1353850b45eb2d72e578f4c36f879f",
            "abf6a1cc528de1901b5fd74310711a0e708692b74cab7af2e9b46952e7733c62",
            "4533f4ff1bcbb044ae4c39f249a620f5b38646de57224e372b39cce1e6c5da9d",
        }
    ),
    "requirement_optimize": frozenset(),
    "platform_example_render": frozenset(
        {
            "d3dcd2304d18ddfb1e36b23b5d846727b790e5cad07db7c3f93627fefdc5e60b",
            "6b60bc2f8ffe530b48ead870b71c83372d2fc66e215dd4979ebf467f7d0194c3",
            "35c7f110c4ff6f52afc3b792dd2c72062d1acabcba9919d11bc32e20384da3fe",
        }
    ),
    "data_description_parse": frozenset(),
}
_LEGACY_EXTRA_DEFAULT_HASHES: dict[str, frozenset[str]] = {
    "非功能测试场景生成": frozenset(),
}


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _next_version(session: Session, prompt_type: str) -> int:
    latest = session.exec(
        select(PromptTemplate)
        .where(PromptTemplate.type == prompt_type)
        .order_by(col(PromptTemplate.version).desc(), col(PromptTemplate.id).desc())
    ).first()
    return max(BUNDLED_PROMPT_VERSION, (latest.version + 1) if latest else 1)


def seed_default_prompts(session: Session) -> None:
    """Seed or safely upgrade bundled prompts without overriding custom actives."""
    for ptype in PROMPT_TYPES:
        path = DEFAULT_PROMPTS_DIR / f"{ptype}.md"
        content = path.read_text(encoding="utf-8")
        active_rows = [
            row
            for row in session.exec(
                select(PromptTemplate).where(
                    PromptTemplate.type == ptype,
                    PromptTemplate.visibility == "system",
                    PromptTemplate.is_active == True,  # noqa: E712
                ).order_by(col(PromptTemplate.id).desc())
            ).all()
            if row.name not in EXTRA_BUNDLED_PROMPT_NAMES
        ]

        if any(row.content == content for row in active_rows):
            continue

        primary_names = _bundled_primary_names(ptype)
        primary_name = default_prompt_name(ptype)
        custom_active = [
            row
            for row in active_rows
            if not (
                row.name in primary_names
                and _content_hash(row.content) in _LEGACY_DEFAULT_HASHES[ptype]
            )
        ]
        if custom_active:
            # Multiple active templates are intentional.  A custom active
            # template must not be disabled or hidden by startup seeding.
            # Keep the refreshed bundled test-point contract available as an
            # inactive option so users can switch to it explicitly.
            if ptype == "test_points" and not session.exec(
                select(PromptTemplate).where(
                    PromptTemplate.type == ptype,
                    PromptTemplate.visibility == "system",
                    PromptTemplate.content == content,
                )
            ).first():
                session.add(
                    PromptTemplate(
                        name=primary_name,
                        type=ptype,
                        content=content,
                        version=_next_version(session, ptype),
                        is_active=False,
                        owner_user_id=None,
                        visibility="system",
                    )
                )
            continue

        legacy_active = [
            row
            for row in active_rows
            if row.name in primary_names
            and _content_hash(row.content) in _LEGACY_DEFAULT_HASHES[ptype]
        ]
        if active_rows and not legacy_active:
            continue

        for row in legacy_active:
            row.is_active = False
            session.add(row)
        if legacy_active:
            # Deactivate the old default before inserting the replacement;
            # the partial unique index is checked per statement.
            session.flush()

        session.add(
            PromptTemplate(
                name=primary_name,
                type=ptype,
                content=content,
                version=_next_version(session, ptype),
                is_active=True,
                owner_user_id=None,
                visibility="system",
                category=DEFAULT_GENERATE_PROMPT_CATEGORY if ptype == "generate" else None,
            )
        )

    for ptype, tpl_name, filename, category in EXTRA_BUNDLED_PROMPTS:
        path = DEFAULT_PROMPTS_DIR / filename
        content = path.read_text(encoding="utf-8")
        accepted_names = frozenset({tpl_name, *_LEGACY_EXTRA_PROMPT_ALIASES.get(tpl_name, ())})
        existing_rows = session.exec(
            select(PromptTemplate).where(
                PromptTemplate.type == ptype,
                PromptTemplate.visibility == "system",
                col(PromptTemplate.name).in_(accepted_names),
            ).order_by(col(PromptTemplate.id).desc())
        ).all()

        if any(row.content == content for row in existing_rows):
            for row in existing_rows:
                if row.content == content and row.category != category:
                    row.category = category
                    session.add(row)
            continue

        legacy_hashes = _LEGACY_EXTRA_DEFAULT_HASHES.get(tpl_name, frozenset())
        legacy_active = [
            row
            for row in existing_rows
            if row.is_active and _content_hash(row.content) in legacy_hashes
        ]
        if existing_rows and not legacy_active:
            continue

        for row in legacy_active:
            row.is_active = False
            session.add(row)
        if legacy_active:
            session.flush()

        session.add(
            PromptTemplate(
                name=tpl_name,
                type=ptype,
                content=content,
                version=_next_version(session, ptype),
                is_active=True,
                owner_user_id=None,
                visibility="system",
                category=category,
            )
        )

    session.commit()
    normalize_single_active_prompts(session)


def normalize_single_active_prompts(session: Session) -> None:
    """Keep only the most recently updated active row for single-active types."""
    prompt_types = session.exec(select(PromptTemplate.type).distinct()).all()
    changed = False
    for prompt_type in prompt_types:
        if prompt_type in MULTI_ACTIVE_PROMPT_TYPES:
            continue
        active_rows = session.exec(
            select(PromptTemplate)
            .where(
                PromptTemplate.type == prompt_type,
                PromptTemplate.is_active == True,  # noqa: E712
            )
            .order_by(
                col(PromptTemplate.updated_at).desc(),
                col(PromptTemplate.id).desc(),
            )
        ).all()
        for row in active_rows[1:]:
            row.is_active = False
            session.add(row)
            changed = True
    if changed:
        session.commit()
