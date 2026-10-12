from __future__ import annotations

from ..models import Entities, Scenario
from .utils import escape_label, to_ascii_id


def render_data_flow_sequence(entities: Entities) -> str:
    """Generate Mermaid sequenceDiagram for Data Flow & Sequence diagram.

    Rules:
    - Select primary scenario (longest or first).
    - If scenarios empty, raise ValueError("no scenarios extracted").
    - 'actor' keyword for actors, 'participant' for components and external systems.
    - Arrows:
      kind == 'sync' -> ->>
      kind == 'reply' -> -->>
      kind == 'async' -> -)
    - Labels escaped without activation/deactivation tokens.
    """
    if not entities.scenarios:
        raise ValueError("no scenarios extracted")

    # Pick longest scenario by number of steps
    scen = max(entities.scenarios, key=lambda s: len(s.steps))
    if not scen.steps:
        raise ValueError("scenario has no steps")

    actor_names = {a.name for a in entities.actors}
    ext_names = {e.name for e in entities.external_systems}
    comp_names = {c.name for c in entities.components}

    # Identify all participating entities in this scenario
    participant_names: list[str] = []
    for st in scen.steps:
        if st.sender and st.sender not in participant_names:
            participant_names.append(st.sender)
        if st.receiver and st.receiver not in participant_names:
            participant_names.append(st.receiver)

    lines = ["sequenceDiagram"]

    # Declare participants
    for name in participant_names:
        escaped_name = escape_label(name)
        if name in actor_names:
            p_id = to_ascii_id(name, prefix="act")
            lines.append(f'    actor {p_id} as {escaped_name}')
        elif name in ext_names:
            p_id = to_ascii_id(name, prefix="ext")
            lines.append(f'    participant {p_id} as {escaped_name}')
        else:
            p_id = to_ascii_id(name, prefix="comp")
            lines.append(f'    participant {p_id} as {escaped_name}')

    def get_id(name: str) -> str:
        if name in actor_names:
            return to_ascii_id(name, prefix="act")
        if name in ext_names:
            return to_ascii_id(name, prefix="ext")
        return to_ascii_id(name, prefix="comp")

    # Render steps
    for st in scen.steps:
        s_id = get_id(st.sender)
        r_id = get_id(st.receiver)
        msg = escape_label(st.message or "message")

        if st.kind == "async":
            lines.append(f"    {s_id}-){r_id}: {msg}")
        elif st.kind == "reply":
            lines.append(f"    {s_id}-->>{r_id}: {msg}")
        else:  # sync or default
            lines.append(f"    {s_id}->>{r_id}: {msg}")

    return "\n".join(lines) + "\n"
