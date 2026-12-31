"""Validate or register a role card with the existing schema.

Run from the repository root with python -m backend.scripts.manage_agent_roles.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.models.schemas import AgentRoleCreate, AgentRoleUpdate
from backend.services.agent_role_service import agent_role_service, render_style_prompt, role_renderer_version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "upsert"))
    parser.add_argument("--file", required=True, type=Path)
    args = parser.parse_args()
    try:
        card = AgentRoleCreate.model_validate_json(args.file.read_text(encoding="utf-8"))
        prompt, digest = render_style_prompt(card.style_config)
        result = {
            "name": card.name, "renderer_version": role_renderer_version(card.style_config),
            "rendered_chars": len(prompt), "content_hash": digest,
        }
        if args.command == "validate":
            result["rendered_prompt"] = prompt
        else:
            from sqlalchemy import select
            from backend.database import SessionLocal
            from backend.models.agent_role import AgentRole

            with SessionLocal() as db:
                role = db.scalar(select(AgentRole).where(AgentRole.name == card.name))
                if role is None:
                    role, revision = agent_role_service.create_role(db, card, created_by=None)
                else:
                    update = AgentRoleUpdate.model_validate(card.model_dump(exclude={"name"}))
                    role, revision = agent_role_service.update_role(db, role, update, created_by=None)
                    # Explicit administrator approval is required after a scripted write.
                    role.is_enabled = False
                db.commit()
                result.update(role_id=role.id, revision_id=revision.id, is_enabled=role.is_enabled)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
