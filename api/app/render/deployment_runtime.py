from __future__ import annotations

from ..models import Container, Entities
from .utils import EntityIdMap, build_entity_id_map, escape_label, to_ascii_id


def render_deployment_runtime(entities: Entities, id_map: EntityIdMap | None = None) -> str:
    """Generate Mermaid flowchart TB for Deployment & Runtime diagram.

    Rules:
    - host -> network -> container
    - container in multiple networks: node rendered in its first network, dashed edge/reference in other networks.
    - label: name, image, ports, env-vars via <br/>
    - volumes in separate subgraph with cylinder shape [("vol_name")], edge `mount <path>`
    """
    dep = entities.deployment
    if not dep or not dep.containers:
        raise ValueError("no deployment containers extracted")

    if id_map is None:
        id_map = build_entity_id_map(entities)

    lines = ["flowchart TB"]

    host_name = dep.hosts[0] if dep.hosts else "Host Infrastructure"
    host_id = id_map.hosts.get(host_name, to_ascii_id(host_name, prefix="host"))
    host_label = escape_label(f"Сервер: {host_name}")

    lines.append(f'    subgraph {host_id} ["{host_label}"]')
    lines.append("        direction TB")

    # Group containers by their primary network across all known networks
    networks = list(dict.fromkeys((dep.networks or []) + [n for c in dep.containers for n in c.networks if n]))
    if not networks:
        networks = ["default-net"]
    net_containers: dict[str, list[Container]] = {n: [] for n in networks}
    unassigned: list[Container] = []

    for cnt in dep.containers:
        if cnt.networks:
            primary_net = cnt.networks[0]
            if primary_net not in net_containers:
                net_containers[primary_net] = []
            net_containers[primary_net].append(cnt)
        else:
            unassigned.append(cnt)

    if unassigned:
        fallback_net = networks[0] if networks else "default-net"
        if fallback_net not in net_containers:
            net_containers[fallback_net] = []
        net_containers[fallback_net].extend(unassigned)

    has_empty_subgraph = False
    # Render network subgraphs for ALL networks
    for net_name, cnt_list in net_containers.items():
        net_id = id_map.networks.get(net_name, to_ascii_id(net_name, prefix="net"))
        net_label = escape_label(f"Сеть: {net_name}")
        lines.append(f'        subgraph {net_id} ["{net_label}"]')

        if not cnt_list:
            has_empty_subgraph = True
            dummy_id = f"{net_id}_dummy"
            lines.append(f'            {dummy_id}[" "]:::empty_net')
        else:
            for cnt in cnt_list:
                cnt_id = id_map.containers.get(cnt.name, to_ascii_id(cnt.name, prefix="cnt"))
                # Build label: name, image, ports, envs
                parts = [f"<b>{escape_label(cnt.name)}</b>"]
                if cnt.image:
                    parts.append(f"образ: {escape_label(cnt.image)}")
                if cnt.ports:
                    parts.append(f"порты: {escape_label(', '.join(cnt.ports))}")
                if cnt.env_vars:
                    parts.append(f"env: {escape_label(', '.join(cnt.env_vars[:3]))}")

                label_content = "<br/>".join(parts)
                lines.append(f'            {cnt_id}["{label_content}"]')

        lines.append("        end")

    # Volumes subgraph
    container_vols = [v.split(":")[0].strip() for c in dep.containers for v in c.volumes if v]
    all_volumes = list(dict.fromkeys((dep.volumes or []) + container_vols))
    if all_volumes:
        lines.append('        subgraph Volumes ["Дисковые тома"]')
        for v in all_volumes:
            v_id = id_map.volumes.get(v, to_ascii_id(v, prefix="vol"))
            v_lbl = escape_label(v)
            lines.append(f'            {v_id}[("{v_lbl}")]')
        lines.append("        end")

    lines.append("    end")

    # Additional network memberships (secondary networks) as dashed edges
    for cnt in dep.containers:
        if len(cnt.networks) > 1:
            cnt_id = id_map.containers.get(cnt.name, to_ascii_id(cnt.name, prefix="cnt"))
            for secondary_net in cnt.networks[1:]:
                sec_net_id = id_map.networks.get(secondary_net, to_ascii_id(secondary_net, prefix="net"))
                lines.append(f'    {cnt_id} -.->|"в сети"| {sec_net_id}')

    # Mount edges to volumes
    if all_volumes:
        for cnt in dep.containers:
            cnt_id = id_map.containers.get(cnt.name, to_ascii_id(cnt.name, prefix="cnt"))
            for v_mount in cnt.volumes:
                # Format: volume:/path
                parts = v_mount.split(":")
                v_name = parts[0].strip()
                mount_path = parts[1].strip() if len(parts) > 1 else ""
                v_id = id_map.volumes.get(v_name, to_ascii_id(v_name, prefix="vol"))
                edge_label = escape_label(f"mount {mount_path}" if mount_path else "mount")
                lines.append(f'    {cnt_id} -->|"{edge_label}"| {v_id}')

    if has_empty_subgraph:
        lines.append("    classDef empty_net fill:none,stroke:none;")

    return "\n".join(lines) + "\n"
