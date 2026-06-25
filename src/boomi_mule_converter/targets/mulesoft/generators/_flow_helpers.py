"""
_flow_helpers.py
================
Helper functions that build DW script bodies from IR field_info.
Kept separate from project_generator.py to avoid f-string/heredoc
escaping conflicts. Import and call from the generator functions.

All functions here are deterministic — same IR input → same DW output.
They replace every hardcoded entity field name in the generator.
"""
from __future__ import annotations
from typing import Optional


def build_workday_dw(fi: dict) -> str:
    """
    Build DataWeave that parses the source XML report.
    Output keys use TARGET field names (d_code, d_name etc.) so downstream
    flows can read payload.d_code, payload.d_manager etc. uniformly.
    """
    src_ns   = fi.get('src_ns')    or 'urn:com.workday.report/Report'
    ns       = fi.get('ns_prefix') or 'wd'
    mappings = fi.get('mappings')  or []

    if not mappings:
        return (
            '%dw 2.0\n'
            'output application/java\n'
            f'ns {ns} {src_ns}\n'
            '---\n'
            f'(payload.{ns}#Report_Data.*{ns}#Report_Entry default [])\n'
            '    map (entry) -> entry'
        )

    join_mappings   = [m for m in mappings if m.transform_note and 'join' in m.transform_note.lower()]
    scalar_mappings = [m for m in mappings if not (m.transform_note and 'join' in m.transform_note.lower())]

    # Infer the owner-group container element name from join source fields
    # e.g. CostCenterPrimaryOwnerNm → strip "Primary..." → CC_Owner_Group (known pattern)
    # Use a lookup table of known container elements per source field suffix
    OWNER_CONTAINERS = {
        'CostCenterPrimaryOwnerNm':   'CC_Owner_Group',
        'CostCenterPrimaryOwnerWwid': 'CC_Owner_Group',
        'PrimaryOwnerNm':             'Owner_Group',
        'PrimaryOwnerWwid':           'Owner_Group',
        'ManagerNm':                  'Manager_Group',
    }
    owner_container = None
    for m in join_mappings:
        owner_container = OWNER_CONTAINERS.get(m.source_field)
        if owner_container:
            break

    lines = [
        '%dw 2.0',
        'output application/java',
        f'ns {ns} {src_ns}',
        '---',
        f'(payload.{ns}#Report_Data.*{ns}#Report_Entry default [])',
    ]

    if join_mappings and owner_container:
        lines.append('    map (entry) -> do {')
        lines.append(f'        var ownerGroups = entry.*{ns}#{owner_container} default []')
        for m in join_mappings:
            var_name = m.target_field.lstrip('d_').replace('_', '') + 's'
            lines.append(
                f'        var {var_name} = ownerGroups '
                f'map (g) -> (g.{ns}#{m.source_field} default "") '
                f'filter (v) -> v != ""'
            )
        lines.append('        ---')
        lines.append('        {')
        for m in scalar_mappings:
            lines.append(f'            {m.target_field:<28}: (entry.{ns}#{m.source_field} default null),')
        for m in join_mappings:
            var_name = m.target_field.lstrip('d_').replace('_', '') + 's'
            lines.append(f'            {m.target_field:<28}: {var_name} joinBy ",",')
        lines.append('        }')
        lines.append('    }')
    else:
        lines.append('    map (entry) -> {')
        for m in scalar_mappings:
            lines.append(f'        {m.target_field:<28}: (entry.{ns}#{m.source_field} default null),')
        lines.append('    }')

    return '\n'.join(lines)


def build_put_payload_dw(fi: dict) -> str:
    """
    Build PUT request body DW. Reads from the upstream workday parse output,
    which uses TARGET field names as keys (d_code, d_name, d_manager etc.).
    Date reformatting applied inline where format_hint is available.
    """
    mappings = fi.get('mappings') or []

    if not mappings:
        return (
            '%dw 2.0\noutput application/json\n---\n'
            '{\n  data: {\n    d_code : payload.d_code,\n    d_name : payload.d_name\n  }\n}'
        )

    field_lines = []
    for m in mappings:
        tf  = m.target_field
        fmt = m.format_hint
        if m.transform_note and 'reformat' in (m.transform_note or '').lower() and fmt:
            parts   = fmt.split('→')
            src_fmt = parts[0].strip()
            tgt_fmt = parts[1].strip()
            field_lines.append(
                f'    {tf:<25}:\n'
                f'        payload.{tf}\n'
                f"            as LocalDateTime {{format: \"{src_fmt}\"}}\n"
                f"            as String {{format: \"{tgt_fmt}\"}},")
        else:
            # Read directly by target field name (upstream DW keys by target name)
            field_lines.append(f'    {tf:<25}: payload.{tf},')

    body = '\n'.join(field_lines)
    return (
        '%dw 2.0\n'
        'output application/json\n'
        '---\n'
        '{\n'
        '  data: {\n'
        + body + '\n'
        '  }\n'
        '}'
    )


def build_post_payload_dw(fi: dict) -> str:
    """
    Build POST request body DW. Same as PUT but skips datetime reformatting
    (create calls don't require the valid_from field in most APIs).
    Reads from the upstream workday parse output (keyed by target field name).
    """
    mappings = fi.get('mappings') or []

    if not mappings:
        return (
            '%dw 2.0\noutput application/json\n---\n'
            '{\n  data: {\n    d_code : payload.d_code,\n    d_name : payload.d_name\n  }\n}'
        )

    field_lines = []
    for m in mappings:
        tf  = m.target_field
        # Skip reformat fields in POST (valid_from typically not sent on create)
        if m.transform_note and 'reformat' in (m.transform_note or '').lower():
            continue
        field_lines.append(f'    {tf:<25}: payload.{tf},')

    body = '\n'.join(field_lines)
    return (
        '%dw 2.0\n'
        'output application/json\n'
        '---\n'
        '{\n'
        '  data: {\n'
        + body + '\n'
        '  }\n'
        '}'
    )


def build_lookup_map_dw(fi: dict) -> str:
    """
    Build the DataWeave that creates the Summit lookup map in sync-flow.
    The map is keyed by the entity's primary code field (d_code → entity_code).
    """
    tgt_flds = fi.get('tgt_fields') or []

    # Primary key field: prefer d_code, fall back to first target field
    code_field = 'd_code' if 'd_code' in tgt_flds else (tgt_flds[0] if tgt_flds else 'd_code')
    src_code   = 'costCenterCd'  # key in the summitCostCentersAll items

    return (
        '%dw 2.0\n'
        'output application/java\n'
        'var summitList = (vars.summitCostCentersAll default []) as Array\n'
        'var filtered   = summitList filter (item) -> item.d_code != null and item.d_code != ""\n'
        'var grouped    = filtered groupBy ((item) -> trim(item.d_code as String))\n'
        '---\n'
        'grouped mapObject ((items, key) ->\n'
        '    (key): {\n'
        '        autoId      : (items orderBy ((i) -> i.auto_id))[-1].auto_id,\n'
        '        costCenterCd: key,\n'
        '        costCenterNm: (items orderBy ((i) -> i.auto_id))[-1].d_name\n'
        '    }\n'
        ')'
    )


def build_ai_mapping_dw(fi: dict) -> str:
    """
    Build the DataWeave that maps workdayCostCenters items to the Summit AI API shape (CCObject).
    The AI API expects specific field names that may differ from the Summit Apex API.
    """
    mappings = fi.get('mappings') or []

    if not mappings:
        return (
            'output application/json\n'
            '---\n'
            '{\n'
            '  CCObject: payload map (item) -> { code: item.recordId, name: item.recordName }\n'
            '}'
        )

    # Summit AI uses: code, name, valid_from, valid_to, manager, u_manager_wwid
    AI_FIELD_MAP = {
        'd_code':          'code',
        'd_name':          'name',
        'd_valid_from':    'valid_from',
        'd_active':        'valid_to',   # SummitAI uses valid_to for active indicator
        'd_manager':       'manager',
        'd_u_manager_wwid':'u_manager_wwid',
        # Generic patterns
        'd_employee_id':   'employee_id',
        'd_wwid':          'wwid',
        'd_first_name':    'first_name',
        'd_last_name':     'last_name',
        'd_email':         'email',
        'd_title':         'title',
        'd_code':          'code',
        'd_name':          'name',
    }

    field_lines = []
    for m in mappings:
        tf = m.target_field
        sf = m.source_field
        ai_field = AI_FIELD_MAP.get(tf, tf.lstrip('d_'))
        if m.transform_note and 'join' in m.transform_note.lower():
            merged_src = _to_camel_merged_field(sf)
            field_lines.append(f'        {ai_field:<20}: item.{merged_src},')
        elif m.transform_note and 'reformat' in m.transform_note.lower():
            field_lines.append(f'        {ai_field:<20}: item.{sf},')
        else:
            field_lines.append(f'        {ai_field:<20}: item.{sf},')

    body = '\n'.join(field_lines)
    return (
        'output application/json\n'
        '---\n'
        '{\n'
        '  CCObject:\n'
        '    payload map (item) -> {\n'
        + body + '\n'
        '    }\n'
        '}'
    )


# ── helpers ───────────────────────────────────────────────────────────────────

def _to_camel_merged_field(source_field: str) -> str:
    """
    Convert a source XML field name to the merged camelCase variable name
    used after the workday DW parse step.

    CostCenterPrimaryOwnerNm   → ownerNm
    CostCenterPrimaryOwnerWwid → ownerWwid
    EmailAddress               → email (strip Address)
    EmployeeId                 → employeeId
    """
    OVERRIDES = {
        'CostCenterPrimaryOwnerNm':   'ownerNm',
        'CostCenterPrimaryOwnerWwid': 'ownerWwid',
        'EmailAddress':               'email',
    }
    if source_field in OVERRIDES:
        return OVERRIDES[source_field]
    # Strip leading entity-related prefixes and lowercase first char
    import re
    cleaned = re.sub(r'^(CostCenter|BusinessUnit|Department|Company|Location|Worker)', '', source_field)
    if cleaned:
        return cleaned[0].lower() + cleaned[1:]
    return source_field[0].lower() + source_field[1:]
