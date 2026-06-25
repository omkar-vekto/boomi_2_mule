import re, uuid
from pathlib import Path
from typing import List


def _safe(name: str) -> str:
    """kebab-case safe name from process name."""
    return re.sub(r"[^a-zA-Z0-9]+", "-", name).lower().strip("-")


def _uid(hint: str = "") -> str:
    """Short unique doc:id."""
    return f"{hint[:4]}-{uuid.uuid4().hex[:8]}" if hint else uuid.uuid4().hex[:12]


MULE_NS = '''xmlns="http://www.mulesoft.org/schema/mule/core"
    xmlns:http="http://www.mulesoft.org/schema/mule/http"
    xmlns:ee="http://www.mulesoft.org/schema/mule/ee/core"
    xmlns:os="http://www.mulesoft.org/schema/mule/os"
    xmlns:doc="http://www.mulesoft.org/schema/mule/documentation"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'''

MULE_NS_SFTP = MULE_NS.replace(
    'xmlns:xsi=',
    'xmlns:sftp="http://www.mulesoft.org/schema/mule/sftp"\n    xmlns:xsi='
)

SCHEMA_CORE   = "http://www.mulesoft.org/schema/mule/core http://www.mulesoft.org/schema/mule/core/current/mule.xsd"
SCHEMA_HTTP   = "http://www.mulesoft.org/schema/mule/http http://www.mulesoft.org/schema/mule/http/current/mule-http.xsd"
SCHEMA_EE     = "http://www.mulesoft.org/schema/mule/ee/core http://www.mulesoft.org/schema/mule/ee/core/current/mule-ee.xsd"
SCHEMA_OS     = "http://www.mulesoft.org/schema/mule/os http://www.mulesoft.org/schema/mule/os/current/mule-os.xsd"
SCHEMA_SFTP   = "http://www.mulesoft.org/schema/mule/sftp http://www.mulesoft.org/schema/mule/sftp/current/mule-sftp.xsd"


def mule_file(*schemas, **ns_extras) -> str:
    sl = "\n        ".join([SCHEMA_CORE] + list(schemas))
    extra_ns = ""
    for k, v in ns_extras.items():
        extra_ns += f'\n    xmlns:{k}="{v}"'
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<mule {MULE_NS}{extra_ns}
    xsi:schemaLocation="
        {sl}">"""


def json_log(flow_name: str, stage: str, extra: str = "") -> str:
    """Compact JSON DW logger message."""
    extras = f",\n        {extra}" if extra else ""
    return (
        f'#[%dw 2.0\n'
        f'    output application/json\n'
        f'    ---\n'
        f'    {{\n'
        f'        processName   : vars.processName default "UNKNOWN",\n'
        f'        flowName      : "{flow_name}",\n'
        f'        stage         : "{stage}",\n'
        f'        correlationId : correlationId{extras}\n'
        f'    }}]'
    )


# ═══════════════════════════════════════════════════════════════════════════════
# FLOW FILES
# ═══════════════════════════════════════════════════════════════════════════════

def scheduler_flow(p: str, s: str, cron: str, tz: str) -> str:
    """Scheduler → set processName + processStartTime → flow-ref main."""
    return f"""{mule_file(SCHEMA_HTTP, SCHEMA_EE, SCHEMA_OS)}

    <!-- Scheduler entry point — cron triggers main orchestration -->
    <flow name="{p}-scheduler-flow" doc:id="{_uid('schd')}">
        <scheduler doc:name="Scheduler" doc:id="{_uid('trig')}">
            <scheduling-strategy>
                <cron expression="${{{s}.costcenters.cron}}" timeZone="${{{s}.costcenters.Timezone}}"/>
            </scheduling-strategy>
        </scheduler>
        <logger level="INFO" doc:name="Scheduler Triggered" doc:id="{_uid('log0')}"
            message='{json_log(p+"-scheduler-flow","TRIGGERED","action: \"Scheduler fired\"")}'/> 
        <set-variable variableName="processName" value="#[app.name]"
            doc:name="Set Process Name" doc:id="{_uid('svpn')}"/>
        <set-variable variableName="processStartTime" value="#[now()]"
            doc:name="Set Start Time" doc:id="{_uid('svst')}"/>
        <flow-ref name="{p}-main-flow" doc:name="Invoke Main Flow" doc:id="{_uid('fref')}"/>
    </flow>

</mule>"""


def main_flow(p: str, clf=None) -> str:
    """Main orchestration flow. Only references flows the classifier actually generated."""
    from boomi_mule_converter.targets.mulesoft.generators.dw_snippets import DW_MAIN_ERROR_DESCRIPTION
    ns = mule_file(SCHEMA_HTTP, SCHEMA_EE, SCHEMA_OS)

    flows = set(clf.flows_to_generate) if clf else {
        "fetch-source-flow", "sync-flow",
        "update-last-run-flow", "error-notification-flow",
    }

    # Only add flow-refs for flows that were actually generated
    body_parts = []
    if "fetch-source-flow" in flows:
        body_parts.append(
            '            <flow-ref name="' + p + '-fetch-source-flow"'
            ' doc:name="Fetch Source and Target" doc:id="' + _uid("frfw") + '"/>'
        )
    if "sync-flow" in flows:
        body_parts.append(
            '            <flow-ref name="' + p + '-sync-flow"'
            ' doc:name="Sync Records" doc:id="' + _uid("frsy") + '"/>'
        )
    if "push-flow" in flows and "fetch-source-flow" not in flows:
        body_parts.append(
            '            <flow-ref name="' + p + '-push-flow"'
            ' doc:name="Push Records" doc:id="' + _uid("frpsh") + '"/>'
        )
    if "update-last-run-flow" in flows:
        body_parts.append(
            '            <flow-ref name="' + p + '-update-last-run-flow"'
            ' doc:name="Update Last Run" doc:id="' + _uid("frlr") + '"/>'
        )
    if "prepare-notification-flow" in flows:
        body_parts.append(
            '            <flow-ref name="' + p + '-prepare-notification-flow"'
            ' doc:name="Send Notification" doc:id="' + _uid("frpn") + '"/>'
        )

    nil_uid = _uid("nil")
    body = "\n".join(body_parts) if body_parts else (
        '            <logger level="INFO" doc:name="Main" doc:id="' + nil_uid +
        '" message="Main flow — see PROCESS_DOCUMENTATION.md"/>'
    )

    fren_uid = _uid("fren")
    error_end = (
        '                    <flow-ref name="' + p + '-error-notification-flow"'
        ' doc:name="Error Notification" doc:id="' + fren_uid + '"/>'
        if "error-notification-flow" in flows else
        '                    <logger level="ERROR" doc:name="Error End" doc:id="' +
        fren_uid + '" message="#[error.description]"/>'
    )

    uid_main = _uid("main")
    uid_lms  = _uid("lms")
    uid_try0 = _uid("try0")
    uid_lme  = _uid("lme")
    uid_oep  = _uid("oep")
    uid_lmer = _uid("lmer")
    uid_bep  = _uid("bep")

    parts = [
        ns,
        "",
        "    <!-- Main orchestration flow -->",
        '    <flow name="' + p + '-main-flow" doc:id="' + uid_main + '">',
        '        <logger level="INFO" doc:name="Main Flow Start" doc:id="' + uid_lms + '"',
        "            message='#[%dw 2.0 output application/json --- {processName: vars.processName default &quot;UNKNOWN&quot;, stage: &quot;START&quot;, correlationId: correlationId}]'/>",
        '        <try doc:name="Try Main Orchestration" doc:id="' + uid_try0 + '">',
        body,
        '        <logger level="INFO" doc:name="Main Flow End" doc:id="' + uid_lme + '"',
        "            message='#[%dw 2.0 output application/json --- {stage: &quot;END&quot;, correlationId: correlationId}]'/>",
        "            <error-handler>",
        '                <on-error-propagate type="ANY" doc:name="Catch All" doc:id="' + uid_oep + '">',
        '                    <logger level="ERROR" doc:name="Main Error" doc:id="' + uid_lmer + '"',
        '                        message="[' + p + '-main-flow] Failed: #[error.description]"/>',
        '                    <ee:transform doc:name="Build Error Payload" doc:id="' + uid_bep + '">',
        "                        <ee:message><ee:set-payload><![CDATA[" + DW_MAIN_ERROR_DESCRIPTION + "]]></ee:set-payload></ee:message>",
        "                    </ee:transform>",
        error_end,
        "                </on-error-propagate>",
        "            </error-handler>",
        "        </try>",
        "    </flow>",
        "",
        "</mule>",
    ]
    return "\n".join(parts)


def authenticate_flow(p: str) -> str:
    return f"""{mule_file(SCHEMA_HTTP, SCHEMA_EE, SCHEMA_OS)}

    <!-- Authentication flow — os:retrieve → choice (TTL <40min reuse, else refresh) -->
    <flow name="{p}-authenticate-flow" doc:id="{_uid('auth')}">
        <logger level="INFO" doc:name="Auth Start" doc:id="{_uid('las')}"
            message='{json_log(p+"-authenticate-flow","START","message: \"Auth flow start\"")}'/> 
        <os:retrieve doc:name="Retrieve Token" doc:id="{_uid('osr')}"
            key="${{os.auth.key}}" target="authData">
            <os:default-value><![CDATA[null]]></os:default-value>
        </os:retrieve>
        <choice doc:name="Token Valid?" doc:id="{_uid('chv')}">
            <when expression='#[vars.jwtToken != null and
vars.tokenGeneratedAt != null and
((now() - (vars.tokenGeneratedAt as DateTime)) as Number {{unit: "minutes"}}) &lt; 40]'>
                <logger level="INFO" doc:name="Token Reused" doc:id="{_uid('ltr')}"
                    message='{json_log(p+"-authenticate-flow","TOKEN_REUSED","message: \"Token reused from cache\"")}'/> 
            </when>
            <otherwise>
                <logger level="INFO" doc:name="Token Refresh" doc:id="{_uid('ltrf')}"
                    message='{json_log(p+"-authenticate-flow","TOKEN_REFRESH","message: \"Fetching new token\"")}'/> 
                <ee:transform doc:name="Build Auth Payload" doc:id="{_uid('bap')}">
                    <ee:message>
                        <ee:set-payload><![CDATA[%dw 2.0
output application/json
---
{{
    "ApiKey"            : p("summit.apex.apiKey"),
    "authenticationType": "APIKEY"
}}]]></ee:set-payload>
                    </ee:message>
                </ee:transform>
                <http:request method="POST" doc:name="POST Summit Authenticate"
                    doc:id="{_uid('haup')}" config-ref="HTTP_Request_configuration-summitApex"
                    path="${{summit.sapi.authenticate.path}}" responseTimeout="1000000">
                    <http:headers><![CDATA[#[output application/java
---
{{
    "Content-Type"  : "application/json",
    "client_id"     : p("target.client_id"),
    "client_secret" : p("target.client_secret"),
    "x-correlation-id": correlationId
}}]]]></http:headers>
                </http:request>
                <ee:transform doc:name="Store JWT Token" doc:id="{_uid('sjt')}">
                    <ee:variables>
                        <ee:set-variable variableName="tokenGeneratedAt"><![CDATA[%dw 2.0
output application/java
---
now()]]></ee:set-variable>
                        <ee:set-variable variableName="jwtToken"><![CDATA[%dw 2.0
output application/java
---
"Bearer " ++ payload.jwtToken]]></ee:set-variable>
                    </ee:variables>
                </ee:transform>
                <os:store doc:name="Store Token" doc:id="{_uid('oss')}" key="${{os.auth.key}}">
                    <os:value><![CDATA[#[{{
                        jwtToken         : vars.jwtToken,
                        tokenGeneratedAt : vars.tokenGeneratedAt
                    }}]]]></os:value>
                </os:store>
                <logger level="INFO" doc:name="Token Stored" doc:id="{_uid('lts')}"
                    message="[{p}-authenticate-flow] Token acquired at #[vars.tokenGeneratedAt]"/>
            </otherwise>
        </choice>
    </flow>

</mule>"""


def summit_ai_flow(p: str, field_info: dict = None) -> str:
    """Summit AI bulk-insert flow.
    Chunks source records into batches of 100, POSTs each to Summit AI SAPI.
    Gated by summitai.flag. Accumulates errors into errorList.
    Variable names and field names derived from IR field_info.
    """
    fi  = field_info or {}
    vsr = fi.get("var_source_records", "sourceRecords")
    vkf = fi.get("var_key_field", "id")
    ent = fi.get("entity", "Record")
    # Build the AI field mapping DW from IR FieldMappings
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_ai_mapping_dw
    ai_dw = build_ai_mapping_dw(fi)
    ns = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    u = {k: _uid(k) for k in ["saif","lsas","svaie","cho","feai","chkd","errl","fe",
                               "svchnk","aitx","tryai","haip","laiok","oecai","laiep",
                               "errlt","lsae"]}
    return ns + """

    <!-- Summit AI bulk-insert flow. Gated by summitai.flag. Chunks of 100. -->
    <flow name="summiAt-sys-api" doc:id="{saif}">
        <logger level="INFO" doc:name="Flow Start" doc:id="{lsas}"
            message='#[%dw 2.0 output application/json --- {{processName: vars.processName default &quot;&quot;, stage: &quot;START&quot;, correlationId: correlationId}}]'/>
        <set-variable variableName="aiEnabled" value="${{summitai.flag}}"
            doc:name="Set AI Enabled Flag" doc:id="{svaie}"/>
        <choice doc:name="Summit AI Enabled?" doc:id="{cho}">
            <when expression='#[vars.aiEnabled == "true"]'>
                <set-variable variableName="aiChunks"
                    value="#[%dw 2.0 output application/java --- (vars.{vsr} default []) groupBy (floor($$ / 100)) pluck $]"
                    doc:name="Chunk Records" doc:id="{feai}"/>
                <logger level="INFO" doc:name="Chunking Done" doc:id="{chkd}"
                    message='#[%dw 2.0 output application/json --- {{stage: &quot;CHUNKING_DONE&quot;, totalChunks: sizeOf(vars.aiChunks), correlationId: correlationId}}]'/>
                <set-variable value="#[[]]" doc:name="Init errorList"
                    doc:id="{errl}" variableName="errorList"/>
                <foreach collection="#[vars.aiChunks]" doc:id="{fe}">
                    <set-variable value="#[payload]" doc:name="Set currentChunk"
                        doc:id="{svchnk}" variableName="currentChunk"/>
                    <ee:transform doc:name="AI Mapping" doc:id="{aitx}">
                        <ee:message>
                            <ee:set-payload><![CDATA[output application/json
---
{{
  CCObject:
    payload map (item) -> {{
""" + ai_dw + """
    }}
}}]]></ee:set-payload>
                        </ee:message>
                    </ee:transform>
                    <try doc:name="Try AI Bulk Insert" doc:id="{tryai}">
                        <http:request method="POST" doc:name="POST Summit AI Bulk Insert"
                            doc:id="{haip}" config-ref="HTTP_Request_configuration_summitai"
                            path="${{summitai.http.path}}" responseTimeout="1000000">
                            <http:headers><![CDATA[#[{{
    "Content-Type"     : "application/json",
    "x-api-key"        : p("summitai.http.x-api-key"),
    "client_id"        : p("summitai.http.client_id"),
    "client_secret"    : p("summitai.http.client_secret"),
    "x-correlation-id" : correlationId
}}]]]></http:headers>
                        </http:request>
                        <logger level="DEBUG" doc:name="AI Chunk Success" doc:id="{laiok}"
                            message="[summiAt-sys-api] Chunk #[vars.counter] sent OK"/>
                        <error-handler>
                            <on-error-continue enableNotifications="true" logException="true"
                                type="ANY" doc:name="AI Chunk Error" doc:id="{oecai}">
                                <logger level="ERROR" doc:name="AI Bulk Insert Error" doc:id="{laiep}"
                                    message="[summiAt-sys-api] Chunk error: #[error.description]"/>
                                <ee:transform doc:name="Accumulate AI Error" doc:id="{errlt}">
                                    <ee:variables>
                                        <ee:set-variable variableName="errorList"><![CDATA[%dw 2.0
output application/java
---
(vars.errorList default []) ++ [{{
    Scenario        : "Summit AI Bulk Insert",
    RecordKeys      : ((vars.currentChunk default []) map ($.{vkf} default "Unknown")) joinBy " | ",
    Response        : (error.description default "ERROR")
                          replace "\\n" with " "
                          replace "\\r" with ""
                          replace "\\"" with "'"
                          replace "," with " ",
    statusCode      : (error.errorMessage.attributes.statusCode default 500)
}}]]]></ee:set-variable>
                                        <ee:set-variable variableName="faultType"><![CDATA[%dw 2.0
output application/json
---
error.errorType.identifier]]></ee:set-variable>
                                        <ee:set-variable variableName="errorDescription"><![CDATA[%dw 2.0
output application/json
---
error.description]]></ee:set-variable>
                                    </ee:variables>
                                </ee:transform>
                            </on-error-continue>
                        </error-handler>
                    </try>
                </foreach>
            </when>
            <otherwise>
                <logger level="INFO" doc:name="AI Skipped"
                    message="#[(vars.processName default '') ++ ' | Summit AI skipped (aiEnabled=false) | correlationId=' ++ correlationId]"/>
            </otherwise>
        </choice>
        <choice doc:name="Any AI Errors?">
            <when expression="#[sizeOf(vars.errorList default []) &gt; 0]">
                <ee:transform doc:name="Build AI Error Notification">
                    <ee:message>
                        <ee:set-payload><![CDATA[%dw 2.0
output application/json
---
{{
  processName      : vars.processName default "",
  errorDescription : vars.errorDescription,
  instanceId       : correlationId,
  faultType        : vars.faultType,
  toAddress        : p("http.email.toAddress"),
  attachmentData   : write(vars.errorList default [], "application/csv")
}}]]></ee:set-payload>
                    </ee:message>
                </ee:transform>
                <flow-ref name="{proc}-error-notification-flow" doc:name="Error Notification"/>
            </when>
            <otherwise>
                <logger level="INFO" doc:name="No AI Errors"
                    message="[summiAt-sys-api] All chunks successful | correlationId=#[correlationId]"/>
            </otherwise>
        </choice>
        <logger level="INFO" doc:name="Flow End" doc:id="{lsae}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;END&quot;, correlationId: correlationId}}]'/>
    </flow>

</mule>""".format(**u, proc=p, vsr=vsr, vkf=vkf)


def fetch_workday_flow(p: str, field_info: dict = None) -> str:
    """Fetch source XML and parse it. Field names derived from IR via field_info."""
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_workday_dw
    fi  = field_info or {}
    ent = fi.get('entity') or p
    ns  = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    dw  = build_workday_dw(fi)
    # Pre-compute names that must survive the string-concatenation break
    fetch_summit_ref = f"{p}-fetch-summit-flow"
    uid_fwdy = _uid('fwdy'); uid_lwfs = _uid('lwfs'); uid_uts = _uid('uts')
    uid_hwdy = _uid('hwdy'); uid_pwx  = _uid('pwx');  uid_sgai = _uid('sgai')
    uid_fsai = _uid('fsai'); uid_fsap = _uid('fsap'); uid_lwfe = _uid('lwfe')
    return (
        ns
        + f"""

    <!-- Fetch source XML, parse namespace, scatter-gather to AI and Apex -->
    <flow name="{p}-fetch-source-flow" doc:id="{uid_fwdy}">
        <logger level="INFO" doc:name="Source Fetch Start" doc:id="{uid_lwfs}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;BEFORE_REQUEST&quot;, correlationId: correlationId}}]'/>
        <until-successful maxRetries="3" doc:name="Until Successful" doc:id="{uid_uts}">
            <http:request method="GET" doc:name="GET Source Fetch {ent}"
                doc:id="{uid_hwdy}" config-ref="HTTP_Request_configuration"
                path="${{workday.costcenters.path}}" responseTimeout="1000000">
                <http:headers><![CDATA[#[output application/java
---
{{
    "client_secret"    : p("source.client_secret"),
    "client_id"        : p("source.client_id"),
    "x-correlation-id" : correlationId
}}]]]></http:headers>
                <http:query-params><![CDATA[#[output application/java --- {{ "format": "simplexml" }}]]]></http:query-params>
            </http:request>
        </until-successful>
        <ee:transform doc:name="Parse Source XML" doc:id="{uid_pwx}">
            <ee:variables>
                <ee:set-variable variableName="{fi.get('var_source_records', 'sourceRecords')}"><![CDATA[""" + dw + f"""]]></ee:set-variable>
            </ee:variables>
        </ee:transform>
        <scatter-gather doc:name="Send to AI and Apex" doc:id="{uid_sgai}">
            <route><flow-ref name="summiAt-sys-api" doc:name="Summit AI" doc:id="{uid_fsai}"/></route>
            <route><flow-ref name="{fetch_summit_ref}" doc:name="Fetch Target" doc:id="{uid_fsap}"/></route>
        </scatter-gather>
        <logger level="INFO" doc:name="Source Fetch End" doc:id="{uid_lwfe}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;END&quot;, correlationId: correlationId}}]'/>
    </flow>

</mule>"""
    )


def fetch_target_flow(p: str, field_info: dict = None) -> str:
    fi = field_info or {}
    ns = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    return f"""{ns}

    <!-- Fetch target system — paginated, recursive flow-ref pattern -->
    <flow name="{p}-fetch-target-flow" doc:id="{_uid('ftf')}">
        <logger level="INFO" doc:name="Fetch Target Start" doc:id="{_uid('lfss')}"
            message='#[%dw 2.0 output application/json --- {{processName: vars.processName default &quot;UNKNOWN&quot;, stage: &quot;START&quot;, correlationId: correlationId}}]'/>
        <set-variable variableName="{fi.get('var_target_records', 'targetRecordsAll')}" value="#[[]]"
            doc:name="Init Target List" doc:id="{_uid('isl')}"/>
        <set-variable variableName="{fi.get('var_target_next', 'targetNextPage')}" value="#['']"
            doc:name="Init Next Page" doc:id="{_uid('inp')}"/>
        <flow-ref name="{p}-fetch-target-page-flow" doc:name="Fetch First Page" doc:id="{_uid('ffp')}"/>
        <logger level="INFO" doc:name="Fetch Summit Done" doc:id="{_uid('lfsd')}"
            message='#[%dw 2.0 output application/json --- {{processName: vars.processName default &quot;UNKNOWN&quot;, stage: &quot;END&quot;, totalRecords: sizeOf(vars.{fi.get("var_target_records","targetRecordsAll")}), correlationId: correlationId}}]'/>
    </flow>

    <!-- Paginated fetch — recursive flow-ref when nextPageURL present -->
    <flow name="{p}-fetch-target-page-flow" doc:id="{_uid('ftpf')}">
        <flow-ref name="{p}-authenticate-flow" doc:name="Ensure Valid Token" doc:id="{_uid('fevt')}"/>
        <until-successful maxRetries="3" doc:name="Until Successful" doc:id="{_uid('utsp')}">
            <http:request method="GET" doc:name="GET Summit Fetch Cost Centers Page"
                doc:id="{_uid('hget')}" config-ref="HTTP_Request_configuration-summitApex"
                path="${{target.path}}" responseTimeout="1000000">
                <http:headers><![CDATA[#[output application/java
---
{{
    "Authorization"   : vars.jwtToken,
    "x-correlation-id": correlationId,
    "nextPageUrl"     : vars.{fi.get("var_target_next","targetNextPage")} default null,
    "client_id"       : p("target.client_id"),
    "client_secret"   : p("target.client_secret")
}}]]]></http:headers>
            </http:request>
        </until-successful>
        <ee:transform doc:name="Accumulate Summit Page" doc:id="{_uid('asp')}">
            <ee:variables>
                <ee:set-variable variableName="{fi.get('var_target_records', 'targetRecordsAll')}"><![CDATA[%dw 2.0
output application/java
---
vars.{fi.get("var_target_records","targetRecordsAll")} ++ (payload.data default [])]]></ee:set-variable>
                <ee:set-variable variableName="{fi.get('var_target_next', 'targetNextPage')}"><![CDATA[%dw 2.0
output application/java
---
payload.metadata.nextPageURL default ""]]></ee:set-variable>
            </ee:variables>
        </ee:transform>
        <choice doc:name="Has Next Page?" doc:id="{_uid('hnp')}">
            <when expression="#[vars.{fi.get("var_target_next","targetNextPage")} != '']">
                <flow-ref name="{p}-fetch-target-page-flow" doc:name="Fetch Next Page" doc:id="{_uid('fnp')}"/>
            </when>
            <otherwise>
                <logger level="INFO" doc:name="Pagination Complete" doc:id="{_uid('lpc')}"
                    message="[{p}-fetch-target-page-flow] All pages fetched. Total: #[sizeOf(vars.{fi.get("var_target_records","targetRecordsAll")})]"/>
            </otherwise>
        </choice>
    </flow>

</mule>"""


def sync_flow(p: str, field_info: dict = None) -> str:
    fi  = field_info or {}
    vsr = fi.get("var_source_records", "sourceRecords")
    vtm = fi.get("var_target_map", "targetRecordMap")
    vkf = fi.get("var_key_field", "id")
    ent = fi.get("entity", "Record")
    ns = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    return f"""{ns}

    <!-- Sync flow — build lookup map, init vars, foreach, choice UPDATE/CREATE, SFTP errors -->
    <flow name="{p}-sync-flow" doc:id="{_uid('sync')}">
        <logger level="INFO" doc:name="Sync Start" doc:id="{_uid('lss')}"
            message='#[%dw 2.0 output application/json --- {{processName: vars.processName default &quot;UNKNOWN&quot;, stage: &quot;START&quot;, correlationId: correlationId}}]'/>
        <ee:transform doc:name="Build Lookup Map" doc:id="{_uid('blm')}">
            <ee:variables>
                <ee:set-variable variableName="{fi.get('var_target_map','targetRecordMap')}"><![CDATA[%dw 2.0
output application/java
var summitList = (vars.{fi.get("var_target_records","targetRecordsAll")} default []) as Array
var filtered   = summitList filter (item) -> item.d_code != null and item.d_code != ""
var grouped    = filtered groupBy ((item) -> trim(item.d_code as String))
---
grouped mapObject ((items, key) ->
    (key): {{
        autoId      : (items orderBy ((i) -> i.auto_id))[-1].auto_id,
        {fi.get("var_key_field","id")}: key,
        d_name: (items orderBy ((i) -> i.auto_id))[-1].d_name
    }}
)]]></ee:set-variable>
            </ee:variables>
        </ee:transform>
        <logger level="INFO" doc:name="Map Built" doc:id="{_uid('lmb')}"
            message="[{p}-sync-flow] Target map: #[sizeOf(vars.{fi.get("var_target_map","targetRecordMap")})] entries"/>
        <set-variable variableName="errorRecords"   value="#[[]]" doc:name="Init Error Records"   doc:id="{_uid('ier')}"/>
        <set-variable variableName="UpdatedRecords" value="#[[]]" doc:name="Init Updated Records" doc:id="{_uid('iur')}"/>
        <set-variable variableName="CreateRecords"  value="#[[]]" doc:name="Init Create Records"  doc:id="{_uid('icr')}"/>
        <foreach doc:name="For Each Source {fi.get('entity', 'Record')}" doc:id="{_uid('fe')}"
            collection="#[vars.{vsr}]">
            <try doc:name="Try Process Record" doc:id="{_uid('tryfe')}">
                <flow-ref name="{p}-authenticate-flow" doc:name="Ensure Valid Token" doc:id="{_uid('fevt2')}"/>
                <set-variable variableName="currentRecord" value="#[payload]"
                    doc:name="Store Current Record" doc:id="{_uid('sccr')}"/>
                <set-variable variableName="currentKey" value="#[payload.{fi.get("var_key_field","id")}]"
                    doc:name="Store Current Key" doc:id="{_uid('sccd')}"/>
                <choice doc:name="Exists in Summit?" doc:id="{_uid('ceis')}">
                    <when expression="#[vars.{fi.get("var_target_map","targetRecordMap")}[payload.{fi.get("var_key_field","id")}] != null]">
                        <logger level="INFO" doc:name="CC Exists Update" doc:id="{_uid('lceu')}"
                            message='#[%dw 2.0 output application/json --- {{stage: &quot;UPDATE&quot;, costCenterCd: payload.{fi.get("var_key_field","id")}, correlationId: correlationId}}]'/>
                        <flow-ref name="{p}-update-flow" doc:name="Update" doc:id="{_uid('fupd')}"/>
                    </when>
                    <otherwise>
                        <logger level="INFO" doc:name="CC Not Exists Create" doc:id="{_uid('lcnc')}"
                            message='#[%dw 2.0 output application/json --- {{stage: &quot;CREATE&quot;, costCenterCd: payload.{fi.get("var_key_field","id")}, correlationId: correlationId}}]'/>
                        <flow-ref name="{p}-create-flow" doc:name="Create" doc:id="{_uid('fcrt')}"/>
                    </otherwise>
                </choice>
                <error-handler>
                    <on-error-continue type="ANY" doc:name="Accumulate Record Error" doc:id="{_uid('oecfe')}">
                        <logger level="ERROR" doc:name="Record Error" doc:id="{_uid('lre')}"
                            message="[{p}-sync-flow] Error: #[error.description] for #[vars.currentKey]"/>
                        <ee:transform doc:name="Accumulate Error" doc:id="{_uid('ace')}">
                            <ee:variables>
                                <ee:set-variable variableName="errorRecords"><![CDATA[%dw 2.0
output application/java
---
vars.errorRecords ++ [{{
    recordKey     : vars.currentKey,
    d_name       : vars.currentRecord.d_name default null,
    scenario     : "FLOW",
    statusCode   : (error.errorMessage.attributes.statusCode default 500),
    request      : write(payload, "application/json", {{indent: false}}) replace "\"" with "'",
    response     : (error.errorType.identifier default "ERROR"),
    StatusCode   : (error.errorMessage.attributes.statusCode default 500)
}}]]]></ee:set-variable>
                            </ee:variables>
                        </ee:transform>
                    </on-error-continue>
                </error-handler>
            </try>
        </foreach>
        <choice doc:name="Any Errors?" doc:id="{_uid('cae')}">
            <when expression="#[sizeOf(vars.errorRecords) &gt; 0]">
                <flow-ref name="{p}-sftp-error-flow" doc:name="SFTP Errors" doc:id="{_uid('fsftp')}"/>
            </when>
            <otherwise>
                <logger level="INFO" doc:name="No Errors" doc:id="{_uid('lne')}"
                    message="[{p}-sync-flow] All records processed cleanly."/>
            </otherwise>
        </choice>
        <logger level="INFO" doc:name="Sync End" doc:id="{_uid('lse')}"
            message="[{p}-sync-flow] Done. Errors: #[sizeOf(vars.errorRecords)]"/>
    </flow>

</mule>"""


def update_flow(p: str, field_info: dict = None) -> str:
    """Update flow. PUT payload and error DW derived from IR field_info."""
    from boomi_mule_converter.targets.mulesoft.generators.dw_snippets import (
        DW_ERROR_RESPONSE, DW_STATUS_CODE, DW_REQUEST_CLEAN)
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_put_payload_dw
    fi   = field_info or {}
    dw_put = build_put_payload_dw(fi)
    ns   = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    u    = {k: _uid(k) for k in ["updf","lus","bpp","scr","caif","tryput","hput",
                                   "sau","luok","oepu","lpe","ape","lanf","aaie"]}
    return (
        ns
        + f"""

    <!-- Update flow: build PUT payload, check autoId, try PUT, accumulate errors -->
    <flow name="{p}-update-flow" doc:id="{u['updf']}">
        <logger level="INFO" doc:name="Update Start" doc:id="{u['lus']}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;START&quot;, correlationId: correlationId}}]'/>
        <ee:transform doc:name="Build PUT Payload" doc:id="{u['bpp']}">
            <ee:message>
                <ee:set-payload><![CDATA[""" + dw_put + f"""]]></ee:set-payload>
            </ee:message>
            <ee:variables>
                <ee:set-variable variableName="summitAutoId"><![CDATA[%dw 2.0
output application/java
---
(vars.{fi.get("var_target_map","targetRecordMap")}[payload.{fi.get("var_key_field","id")}].autoId) default null]]></ee:set-variable>
            </ee:variables>
        </ee:transform>
        <set-variable variableName="currentRequest"
            value='#[%dw 2.0 output application/java --- write(payload, "application/json")]'
            doc:name="Store Request" doc:id="{u['scr']}"/>
        <choice doc:name="AutoId Found?" doc:id="{u['caif']}">
            <when expression="#[vars.summitAutoId != null]">
                <try doc:name="Try PUT" doc:id="{u['tryput']}">
                    <http:request method="PUT" doc:name="PUT Summit Update"
                        doc:id="{u['hput']}" config-ref="HTTP_Request_configuration-summitApex"
                        path="#[p('target.path') ++ &quot;/&quot; ++ vars.summitAutoId]"
                        responseTimeout="1000000">
                        <http:headers><![CDATA[#[{{
    "Authorization"   : vars.jwtToken,
    "Content-Type"    : "application/json",
    "x-correlation-id": correlationId,
    "client_id"       : p("target.client_id"),
    "client_secret"   : p("target.client_secret")
}}]]]></http:headers>
                    </http:request>
                    <set-variable variableName="UpdatedRecords"
                        value="#[(vars.UpdatedRecords default []) ++ [vars.currentKey]]"
                        doc:name="Accumulate Updated" doc:id="{u['sau']}"/>
                    <logger level="DEBUG" doc:name="Update Success" doc:id="{u['luok']}"
                        message="[{p}-update-flow] Updated #[vars.currentKey]"/>
                    <error-handler>
                        <on-error-continue type="ANY" doc:name="PUT Error" doc:id="{u['oepu']}">
                            <logger level="ERROR" doc:name="PUT Error Log" doc:id="{u['lpe']}"
                                message="[{p}-update-flow] Error: #[error.description]"/>
                            <ee:transform doc:name="Accumulate PUT Error" doc:id="{u['ape']}">
                                <ee:variables>
                                    <ee:set-variable variableName="errorRecords"><![CDATA[%dw 2.0
output application/java
---
vars.errorRecords ++ [{{
    recordKey     : vars.currentKey,
    d_name       : vars.currentRecord.d_name default "",
    scenario     : "UPDATE",
    request      : """ + DW_REQUEST_CLEAN + """,
    response     : """ + DW_ERROR_RESPONSE + """,
    StatusCode   : """ + DW_STATUS_CODE + f""",
    ProcessedAt  : now() as String
}}]]]></ee:set-variable>
                                </ee:variables>
                            </ee:transform>
                        </on-error-continue>
                    </error-handler>
                </try>
            </when>
            <otherwise>
                <logger level="ERROR" doc:name="AutoId Not Found" doc:id="{u['lanf']}"
                    message="[{p}-update-flow] AutoId NOT FOUND for #[vars.currentKey]"/>
                <ee:transform doc:name="Accumulate AutoId Error" doc:id="{u['aaie']}">
                    <ee:variables>
                        <ee:set-variable variableName="errorRecords"><![CDATA[%dw 2.0
output application/java
---
vars.errorRecords ++ [{{
    recordKey     : vars.currentKey,
    d_name       : vars.currentRecord.d_name default null,
    scenario     : "UPDATE",
    statusCode   : (error.errorMessage.attributes.statusCode default 500),
    request      : """ + DW_REQUEST_CLEAN + """,
    response     : (error.description default "ERROR")
                       replace "\n" with " " replace "\r" with ""
                       replace "\"" with "'" replace "," with " ",
    StatusCode   : (error.errorMessage.attributes.statusCode default 500)
}}]]]></ee:set-variable>
                    </ee:variables>
                </ee:transform>
            </otherwise>
        </choice>
    </flow>

</mule>"""
    )


def create_flow(p: str, field_info: dict = None) -> str:
    """Create flow. POST payload DW derived from IR field_info."""
    from boomi_mule_converter.targets.mulesoft.generators.dw_snippets import (
        DW_ERROR_RESPONSE, DW_STATUS_CODE, DW_REQUEST_CLEAN)
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_post_payload_dw
    fi   = field_info or {}
    dw_post = build_post_payload_dw(fi)
    ns   = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    u    = {k: _uid(k) for k in ["crtf","lcs","bpostpl","scr2","trypost","hpost",
                                   "sac","lcok","oepoc","lpce","aposte"]}
    return (
        ns
        + f"""

    <!-- Create flow: build POST payload, try POST, accumulate errors -->
    <flow name="{p}-create-flow" doc:id="{u['crtf']}">
        <logger level="INFO" doc:name="Create Start" doc:id="{u['lcs']}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;START&quot;, correlationId: correlationId}}]'/>
        <ee:transform doc:name="Build POST Payload" doc:id="{u['bpostpl']}">
            <ee:message>
                <ee:set-payload><![CDATA[""" + dw_post + f"""]]></ee:set-payload>
            </ee:message>
        </ee:transform>
        <set-variable variableName="currentRequest"
            value='#[%dw 2.0 output application/java --- write(payload, "application/json")]'
            doc:name="Store Request" doc:id="{u['scr2']}"/>
        <try doc:name="Try POST" doc:id="{u['trypost']}">
            <http:request method="POST" doc:name="POST Summit Create"
                doc:id="{u['hpost']}" config-ref="HTTP_Request_configuration-summitApex"
                path="${{target.path}}" responseTimeout="1000000">
                <http:headers><![CDATA[#[{{
    "Authorization"   : vars.jwtToken,
    "Content-Type"    : "application/json",
    "x-correlation-id": correlationId,
    "client_id"       : p("target.client_id"),
    "client_secret"   : p("target.client_secret")
}}]]]></http:headers>
            </http:request>
            <set-variable variableName="CreateRecords"
                value="#[(vars.CreateRecords default []) ++ [vars.currentKey]]"
                doc:name="Accumulate Created" doc:id="{u['sac']}"/>
            <logger level="DEBUG" doc:name="Create Success" doc:id="{u['lcok']}"
                message="[{p}-create-flow] Created #[vars.currentKey]"/>
            <error-handler>
                <on-error-continue type="ANY" doc:name="Create Error" doc:id="{u['oepoc']}">
                    <logger level="ERROR" doc:name="POST Error" doc:id="{u['lpce']}"
                        message="[{p}-create-flow] Error: #[error.description]"/>
                    <ee:transform doc:name="Accumulate POST Error" doc:id="{u['aposte']}">
                        <ee:variables>
                            <ee:set-variable variableName="errorRecords"><![CDATA[%dw 2.0
output application/java
---
vars.errorRecords ++ [{{
    recordKey     : vars.currentKey,
    d_name       : vars.currentRecord.d_name default "",
    scenario     : "CREATE",
    request      : """ + DW_REQUEST_CLEAN + """,
    response     : """ + DW_ERROR_RESPONSE + """,
    StatusCode   : """ + DW_STATUS_CODE + """,
    ProcessedAt  : now() as String
}}]]]></ee:set-variable>
                        </ee:variables>
                    </ee:transform>
                </on-error-continue>
            </error-handler>
        </try>
    </flow>

</mule>"""
    )


def sftp_error_flow(p: str) -> str:
    ns = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    return f"""{ns}

    <!-- SFTP error flow — build error JSON, until-successful POST to SFTP sys-api, notify -->
    <flow name="{p}-sftp-error-flow" doc:id="{_uid('sftpf')}">
        <logger level="INFO" doc:name="SFTP Write Start" doc:id="{_uid('lsws')}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;WRITE&quot;, correlationId: correlationId}}]'/>
        <set-variable variableName="sftpFilePath" doc:name="Set SFTP File Path"
            doc:id="{_uid('ssfp')}" value="#[p('sftp.file.costcentersErrorsPrefix')]"/>
        <ee:transform doc:name="Build SFTP Payload" doc:id="{_uid('bsfp')}">
            <ee:message>
                <ee:set-payload><![CDATA[%dw 2.0
output application/json
---
{{
    sourceFileName: vars.sftpFilePath,
    records: (vars.errorRecords default []) map (err) -> {{
        Scenario     : err.scenario,
        RecordKey     : err.currentKey default err.costCenterCd default "",
        Request      : err.request,
        Response     : err.response,
        StatusCode   : err.StatusCode,
        ProcessedAt  : now() as String {{format: "yyyy-MM-dd HH:mm:ss"}}
    }}
}}]]></ee:set-payload>
            </ee:message>
        </ee:transform>
        <until-successful maxRetries="3" doc:name="Until Successful SFTP" doc:id="{_uid('utss')}">
            <http:request method="POST" doc:name="POST SFTP Error File"
                doc:id="{_uid('hsftp')}" config-ref="HTTP_Request_configuration_SFTP"
                path="${{sftp.path.base}}" responseTimeout="1000000">
                <http:headers><![CDATA[#[{{
    "client_id"       : p("sftp.client_id"),
    "client_secret"   : p("sftp.client_secret"),
    "x-correlation-id": correlationId,
    "processName"     : "costcenters"
}}]]]></http:headers>
            </http:request>
        </until-successful>
        <ee:transform doc:name="Build Error Notification Payload" doc:id="{_uid('benp')}">
            <ee:message>
                <ee:set-payload><![CDATA[%dw 2.0
output application/json
---
{{
  processName      : vars.processName default "{p}",
  errorDescription : "Some records failed during Cost Center sync. "
                     ++ "Total failed: " ++ (sizeOf(vars.errorRecords) as String)
                     ++ ". Error file: " ++ (vars.sftpFilePath default "N/A"),
  instanceId       : correlationId,
  faultType        : "PARTIAL_FAILURE",
  toAddress        : p("http.email.toAddress")
}}]]></ee:set-payload>
            </ee:message>
        </ee:transform>
        <flow-ref name="{p}-error-notification-flow" doc:name="Error Notification" doc:id="{_uid('fren2')}"/>
        <logger level="INFO" doc:name="SFTP Done" doc:id="{_uid('lsd')}"
            message="[{p}-sftp-error-flow] Error file written successfully."/>
    </flow>

</mule>"""


def error_notification_flow(p: str) -> str:
    ns = mule_file(SCHEMA_HTTP)
    return f"""{ns}

    <!-- Error notification — POST to email sys-api -->
    <flow name="{p}-error-notification-flow" doc:id="{_uid('enf')}">
        <logger level="DEBUG" doc:name="Email API Start" doc:id="{_uid('leas')}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;REQUEST&quot;, correlationId: correlationId}}]'/>
        <http:request method="POST" doc:name="POST Email Notification"
            doc:id="{_uid('hen')}" config-ref="HTTP_Request_configuration_email"
            path="${{http.email.path}}" responseTimeout="1000000">
            <http:headers><![CDATA[#[{{
    "client_id"       : p("http.email.client_id"),
    "client_secret"   : p("http.email.client_secret"),
    "Content-Type"    : "application/json",
    "x-correlation-id": correlationId
}}]]]></http:headers>
        </http:request>
        <logger level="DEBUG" doc:name="Email API Success" doc:id="{_uid('leas2')}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;RESPONSE&quot;, statusCode: attributes.statusCode default &quot;N/A&quot;, correlationId: correlationId}}]'/>
    </flow>

</mule>"""


def update_last_run_flow(p: str) -> str:
    ns = mule_file(SCHEMA_EE)
    return f"""{ns}

    <!-- Update last run — set end time, calculate duration, logger -->
    <flow name="{p}-update-last-run-flow" doc:id="{_uid('ulrf')}">
        <logger level="INFO" doc:name="Last Run Start" doc:id="{_uid('llrs')}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;START&quot;, processStartTime: (vars.processStartTime as String) default &quot;null&quot;, correlationId: correlationId}}]'/>
        <set-variable variableName="processEndTime" value="#[now()]"
            doc:name="Set End Time" doc:id="{_uid('set')}"/>
        <ee:transform doc:name="Calculate Duration" doc:id="{_uid('cd')}">
            <ee:message>
                <ee:set-payload><![CDATA[%dw 2.0
output application/json
---
do {{
    var startMs = (vars.processStartTime as DateTime) as Number {{unit: "milliseconds"}}
    var endMs   = (vars.processEndTime   as DateTime) as Number {{unit: "milliseconds"}}
    var diffMs  = endMs - startMs
    var seconds = floor(diffMs / 1000)
    var minutes = floor(seconds / 60)
    var hours   = floor(minutes / 60)
    ---
    {{
        startTime        : vars.processStartTime as String {{format: "yyyy-MM-dd'T'HH:mm:ss.SSS"}},
        endTime          : vars.processEndTime   as String {{format: "yyyy-MM-dd'T'HH:mm:ss.SSS"}},
        durationMs       : diffMs,
        durationSeconds  : diffMs / 1000,
        durationFormatted: hours ++ "h " ++ (minutes mod 60) ++ "m " ++ (seconds mod 60) ++ "s"
    }}
}}]]></ee:set-payload>
            </ee:message>
        </ee:transform>
        <logger level="INFO" doc:name="Process Complete" doc:id="{_uid('lpc2')}"
            message='#[%dw 2.0 output application/json --- {{stage: &quot;PROCESS_COMPLETE&quot;, duration: payload.durationFormatted, durationMs: payload.durationMs, correlationId: correlationId}}]'/>
    </flow>

</mule>"""


def global_config(p: str, s: str) -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns:secure-properties="http://www.mulesoft.org/schema/mule/secure-properties"
    xmlns:sftp="http://www.mulesoft.org/schema/mule/sftp"
    xmlns:os="http://www.mulesoft.org/schema/mule/os"
    xmlns:http="http://www.mulesoft.org/schema/mule/http"
    xmlns="http://www.mulesoft.org/schema/mule/core"
    xmlns:doc="http://www.mulesoft.org/schema/mule/documentation"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xsi:schemaLocation="
        http://www.mulesoft.org/schema/mule/core http://www.mulesoft.org/schema/mule/core/current/mule.xsd
        http://www.mulesoft.org/schema/mule/http http://www.mulesoft.org/schema/mule/http/current/mule-http.xsd
        http://www.mulesoft.org/schema/mule/sftp http://www.mulesoft.org/schema/mule/sftp/current/mule-sftp.xsd
        http://www.mulesoft.org/schema/mule/os http://www.mulesoft.org/schema/mule/os/current/mule-os.xsd
        http://www.mulesoft.org/schema/mule/secure-properties http://www.mulesoft.org/schema/mule/secure-properties/current/mule-secure-properties.xsd">

    <configuration-properties file="properties/${mule.env}.config.yaml" doc:name="Config Properties"/>
    <global-property name="mule.env" value="dev" doc:name="Default Env"/>

    <os:object-store name="Object_store" doc:name="Object store"/>
        <os:object-store name="{proc_name}-cache" persistent="true" doc:name="{proc_name} cache"/>

    <http:request-config name="HTTP_Request_configuration" doc:name="Workday RaaS HTTP Config">
        <http:request-connection protocol="${workday.protocol}" host="${workday.host}" port="${workday.port}">
            <reconnection><reconnect frequency="20000"/></reconnection>
        </http:request-connection>
    </http:request-config>

    <http:request-config name="HTTP_Request_configuration-summitApex" doc:name="Summit Apex HTTP Config">
        <http:request-connection protocol="${summit.sapi.protocol}" host="${summit.sapi.host}" port="${summit.sapi.port}">
            <reconnection><reconnect frequency="20000"/></reconnection>
        </http:request-connection>
    </http:request-config>

    <http:request-config name="HTTP_Request_configuration_email" doc:name="Email Notification HTTP Config">
        <http:request-connection protocol="${http.email.protocol}" host="${http.email.host}" port="${http.email.port}">
            <reconnection><reconnect frequency="20000"/></reconnection>
        </http:request-connection>
    </http:request-config>

    <http:request-config name="HTTP_Request_configuration_SFTP" doc:name="SFTP SYS API HTTP Config">
        <http:request-connection protocol="${sftp.protocol}" host="${sftp.host}" port="${sftp.port}">
            <reconnection><reconnect frequency="20000"/></reconnection>
        </http:request-connection>
    </http:request-config>

    <http:request-config name="HTTP_Request_configuration_summitai" doc:name="Summit AI HTTP Config">
        <http:request-connection protocol="${summitai.http.protocol}" host="${summitai.http.host}" port="${summitai.http.port}">
            <reconnection><reconnect frequency="20000"/></reconnection>
        </http:request-connection>
    </http:request-config>

</mule>""".replace("{proc_name}", p)


def yaml_config(env: str, p: str, s: str) -> str:
    # Derive SFTP error file prefix from safe process name
    err_prefix = "".join(w.capitalize() for w in p.replace("-", " ").split()) + "Errors"
    cron = {"dev": "0 0 18 * * ?", "qa": "0 0 20 * * ?", "prod": "0 0 22 * * ?"}.get(env, "0 0 18 * * ?")
    return f"""# {env.upper()} environment configuration — REPLACE placeholders before deployment

workday:
  host: "{env}-wd-raas-sys-api.example.cloudhub.io"
  port: "443"
  protocol: "HTTPS"
  costcenters:
    path: "/api/summit-ai-cost-center"
  client_id: "PLACEHOLDER_{env.upper()}_CLIENT_ID"
  client_secret: "PLACEHOLDER_{env.upper()}_CLIENT_SECRET"

summit:
  sapi:
    host: "{env}-summit-apex-hr-sys-api.example.cloudhub.io"
    port: "443"
    protocol: "HTTPS"
    client_id: "PLACEHOLDER_{env.upper()}_SUMMIT_CLIENT_ID"
    client_secret: "PLACEHOLDER_{env.upper()}_SUMMIT_CLIENT_SECRET"
    authenticate:
      path: "/api/authenticate"  # override with actual endpoint
    costcenters:
      path: "/api/{p}"  # override with actual endpoint
      pageLimit: "1000"
  apex:
    apiKey: "PLACEHOLDER_{env.upper()}_APEX_API_KEY"

summitai:
  flag: "true"
  http:
    protocol: "HTTPS"
    host: "{env}-summit-ai-hr-sys-api.example.cloudhub.io"
    port: "443"
    path: "/api/{p}"  # override with actual Summit AI endpoint
    client_id: "PLACEHOLDER_{env.upper()}_AI_CLIENT_ID"
    client_secret: "PLACEHOLDER_{env.upper()}_AI_CLIENT_SECRET"

http:
  email:
    protocol: "HTTPS"
    host: "{env}-send-email-notify-sys-api.example.cloudhub.io"
    port: "443"
    path: "/api/email"
    toAddress: "alerts-{env}@example.com"
    client_id: "PLACEHOLDER_{env.upper()}_EMAIL_CLIENT_ID"
    client_secret: "PLACEHOLDER_{env.upper()}_EMAIL_CLIENT_SECRET"

sftp:
  protocol: "HTTPS"
  host: "{env}-sftp-notify-sys-api.example.cloudhub.io"
  port: "443"
  client_id: "PLACEHOLDER_{env.upper()}_SFTP_CLIENT_ID"
  client_secret: "PLACEHOLDER_{env.upper()}_SFTP_CLIENT_SECRET"
  path:
    base: "/api/errors"
  file:
    costcentersErrorsPrefix: "{err_prefix}"

token:
  expiry:
    minutes: "40"

scheduler:
  costcenters:
    cron: "{cron}"
    Timezone: "America/Chicago"

os:
  auth:
    key: "authToken"

categoryName: "com.example.{p}"
"""


def pom_xml(p: str, group: str = "com.example") -> str:
    artifact = p.replace("_", "-")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0"
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
    <modelVersion>4.0.0</modelVersion>
    <groupId>{group}</groupId>
    <artifactId>{artifact}</artifactId>
    <version>1.0.0-SNAPSHOT</version>
    <packaging>mule-application</packaging>
    <name>{artifact}</name>
    <properties>
        <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
        <app.runtime>4.9.10</app.runtime>
        <mule.maven.plugin.version>4.5.3</mule.maven.plugin.version>
        <munit.version>3.6.1</munit.version>
    </properties>
    <build>
        <plugins>
            <plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-clean-plugin</artifactId><version>3.2.0</version></plugin>
            <plugin>
                <groupId>org.mule.tools.maven</groupId><artifactId>mule-maven-plugin</artifactId>
                <version>${{mule.maven.plugin.version}}</version><extensions>true</extensions>
            </plugin>
            <plugin>
                <groupId>com.mulesoft.munit.tools</groupId><artifactId>munit-maven-plugin</artifactId>
                <version>${{munit.version}}</version>
                <executions><execution><id>test</id><phase>test</phase><goals><goal>test</goal><goal>coverage-report</goal></goals></execution></executions>
                <configuration><coverage><runCoverage>true</runCoverage><formats><format>html</format></formats></coverage></configuration>
            </plugin>
        </plugins>
    </build>
    <dependencies>
        <dependency><groupId>org.mule.connectors</groupId><artifactId>mule-http-connector</artifactId><version>1.10.6</version><classifier>mule-plugin</classifier></dependency>
        <dependency><groupId>org.mule.connectors</groupId><artifactId>mule-sockets-connector</artifactId><version>1.2.7</version><classifier>mule-plugin</classifier></dependency>
        <dependency><groupId>org.mule.connectors</groupId><artifactId>mule-objectstore-connector</artifactId><version>1.2.4</version><classifier>mule-plugin</classifier></dependency>
        <dependency><groupId>org.mule.connectors</groupId><artifactId>mule-sftp-connector</artifactId><version>2.5.1</version><classifier>mule-plugin</classifier></dependency>
        <dependency><groupId>com.mulesoft.modules</groupId><artifactId>mule-secure-configuration-property-module</artifactId><version>1.3.0</version><classifier>mule-plugin</classifier></dependency>
        <dependency><groupId>com.mulesoft.munit</groupId><artifactId>munit-runner</artifactId><version>${{munit.version}}</version><classifier>mule-plugin</classifier><scope>test</scope></dependency>
        <dependency><groupId>com.mulesoft.munit</groupId><artifactId>munit-tools</artifactId><version>${{munit.version}}</version><classifier>mule-plugin</classifier><scope>test</scope></dependency>
        <dependency><groupId>org.mule.weave</groupId><artifactId>assertions</artifactId><version>1.2.1</version><scope>test</scope></dependency>
    </dependencies>
    <repositories>
        <repository><id>anypoint-exchange-v3</id><name>Anypoint Exchange</name><url>https://maven.anypoint.mulesoft.com/api/v3/maven</url></repository>
        <repository><id>mulesoft-releases</id><name>MuleSoft Releases Repository</name><url>https://repository.mulesoft.org/nexus/repository/releases/</url></repository>
    </repositories>
    <pluginRepositories>
        <pluginRepository><id>mulesoft-releases</id><name>MuleSoft Releases</name><url>https://repository.mulesoft.org/nexus/repository/releases/</url><snapshots><enabled>false</enabled></snapshots></pluginRepository>
    </pluginRepositories>
</project>"""


def log4j2_xml(p: str) -> str:
    log_file = p.replace("-", "_")
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Configuration>
    <Appenders>
        <RollingFile name="file"
            fileName="${{sys:mule.home}}${{sys:file.separator}}logs${{sys:file.separator}}{log_file}.log"
            filePattern="${{sys:mule.home}}${{sys:file.separator}}logs${{sys:file.separator}}{log_file}-%i.log">
            <PatternLayout pattern="%-5p %d [%t] [processor: %X{{processorPath}}; event: %X{{correlationId}}] %c: %m%n"/>
            <SizeBasedTriggeringPolicy size="10 MB"/>
            <DefaultRolloverStrategy max="10"/>
        </RollingFile>
    </Appenders>
    <Loggers>
        <AsyncLogger name="org.mule.service.http" level="WARN"/>
        <AsyncLogger name="org.mule.extension.http" level="WARN"/>
        <AsyncLogger name="org.mule.runtime.core.internal.processor.LoggerMessageProcessor" level="INFO"/>
        <AsyncLogger name="com.example.{p}" level="DEBUG"/>
        <AsyncRoot level="INFO"><AppenderRef ref="file"/></AsyncRoot>
    </Loggers>
</Configuration>"""


def munit_update_flow(p: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns:munit="http://www.mulesoft.org/schema/mule/munit"
    xmlns:munit-tools="http://www.mulesoft.org/schema/mule/munit-tools"
    xmlns="http://www.mulesoft.org/schema/mule/core"
    xsi:schemaLocation="
        http://www.mulesoft.org/schema/mule/core http://www.mulesoft.org/schema/mule/core/current/mule.xsd
        http://www.mulesoft.org/schema/mule/munit http://www.mulesoft.org/schema/mule/munit/current/mule-munit.xsd
        http://www.mulesoft.org/schema/mule/munit-tools http://www.mulesoft.org/schema/mule/munit-tools/current/mule-munit-tools.xsd">
    <munit:config name="{p}-update-flow-test-suite.xml"/>
    <munit:test name="{p}-update-flow-success-test">
        <munit:behavior>
            <munit-tools:mock-when processor="http:request">
                <munit-tools:with-attributes><munit-tools:with-attribute attributeName="method" whereValue="PUT"/></munit-tools:with-attributes>
                <munit-tools:then-return><munit-tools:payload value='#[{{status: "SUCCESS"}}]' mediaType="application/json"/></munit-tools:then-return>
            </munit-tools:mock-when>
        </munit:behavior>
        <munit:execution>
            <munit:set-event>
                <munit:payload value='{{"recordId":"TEST-001","recordName":"Test Record","validFromDt":"2023-01-01 12:00:00.000"}}' mediaType="application/json"/>
                <munit:variables>
                    <munit:variable key="jwtToken" value="'Bearer test-token'"/>
                    <munit:variable key="currentKey" value="'TEST001'"/>
                    <munit:variable key="errorRecords" value="#[[]]"/>
                    <munit:variable key="targetRecordMap" value="#[{{'TEST-001': {{autoId: 'ABC123'}}}}]"/>
                    <munit:variable key="currentCostCenterRecord" value="#[{{recordName: 'Test Record'}}]"/>
                </munit:variables>
            </munit:set-event>
            <flow-ref name="{p}-update-flow"/>
        </munit:execution>
        <munit:validation>
            <munit-tools:assert-that expression="#[vars.errorRecords]" is="#[MunitTools::equalTo([])]"/>
        </munit:validation>
    </munit:test>
    <munit:test name="{p}-update-flow-autoid-not-found-test">
        <munit:execution>
            <munit:set-event>
                <munit:payload value='{{"recordId":"TEST-001","recordName":"Test Record","validFromDt":"2023-01-01 12:00:00.000"}}' mediaType="application/json"/>
                <munit:variables>
                    <munit:variable key="jwtToken" value="'Bearer test-token'"/>
                    <munit:variable key="currentKey" value="'TEST001'"/>
                    <munit:variable key="errorRecords" value="#[[]]"/>
                    <munit:variable key="targetRecordMap" value="#[[]]"/>
                    <munit:variable key="currentCostCenterRecord" value="#[{{recordName: 'Test Record'}}]"/>
                </munit:variables>
            </munit:set-event>
            <flow-ref name="{p}-update-flow"/>
        </munit:execution>
        <munit:validation>
            <munit-tools:assert-that expression="#[sizeOf(vars.errorRecords)]" is="#[MunitTools::equalTo(1)]"/>
            <munit-tools:assert-that expression="#[vars.errorRecords[0].response]" is="#[MunitTools::equalTo('ERROR')]"/>
        </munit:validation>
    </munit:test>
</mule>"""


def munit_sftp_flow(p: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns:munit="http://www.mulesoft.org/schema/mule/munit"
    xmlns:munit-tools="http://www.mulesoft.org/schema/mule/munit-tools"
    xmlns="http://www.mulesoft.org/schema/mule/core"
    xsi:schemaLocation="
        http://www.mulesoft.org/schema/mule/core http://www.mulesoft.org/schema/mule/core/current/mule.xsd
        http://www.mulesoft.org/schema/mule/munit http://www.mulesoft.org/schema/mule/munit/current/mule-munit.xsd
        http://www.mulesoft.org/schema/mule/munit-tools http://www.mulesoft.org/schema/mule/munit-tools/current/mule-munit-tools.xsd">
    <munit:config name="{p}-sftp-error-flow-test-suite.xml"/>
    <munit:test name="{p}-sftp-error-flow-test">
        <munit:behavior>
            <munit-tools:mock-when processor="http:request">
                <munit-tools:with-attributes><munit-tools:with-attribute attributeName="method" whereValue="POST"/></munit-tools:with-attributes>
                <munit-tools:then-return><munit-tools:payload value='#[{{status: "OK"}}]' mediaType="application/json"/></munit-tools:then-return>
            </munit-tools:mock-when>
            <munit-tools:mock-when processor="flow-ref">
                <munit-tools:with-attributes><munit-tools:with-attribute attributeName="name" whereValue="{p}-error-notification-flow"/></munit-tools:with-attributes>
            </munit-tools:mock-when>
        </munit:behavior>
        <munit:execution>
            <munit:set-event>
                <munit:variables>
                    <munit:variable key="errorRecords" value='#[[{{recordId: "40002", recordName: "Finance", scenario: "UPDATE", request: "req", response: "ERR", StatusCode: 500}}]]'/>
                    <munit:variable key="processName" value="'{p}'"/>
                </munit:variables>
            </munit:set-event>
            <flow-ref name="{p}-sftp-error-flow"/>
        </munit:execution>
        <munit:validation>
            <munit-tools:assert-that expression="#[payload.records]" is="#[MunitTools::notNullValue()]"/>
        </munit:validation>
    </munit:test>
</mule>"""


def munit_error_notification_flow(p: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns:munit="http://www.mulesoft.org/schema/mule/munit"
    xmlns:munit-tools="http://www.mulesoft.org/schema/mule/munit-tools"
    xmlns="http://www.mulesoft.org/schema/mule/core"
    xsi:schemaLocation="
        http://www.mulesoft.org/schema/mule/core http://www.mulesoft.org/schema/mule/core/current/mule.xsd
        http://www.mulesoft.org/schema/mule/munit http://www.mulesoft.org/schema/mule/munit/current/mule-munit.xsd
        http://www.mulesoft.org/schema/mule/munit-tools http://www.mulesoft.org/schema/mule/munit-tools/current/mule-munit-tools.xsd">
    <munit:config name="{p}-error-notification-flow-test-suite.xml"/>
    <munit:test name="{p}-error-notification-flow-test">
        <munit:behavior>
            <munit-tools:mock-when processor="http:request">
                <munit-tools:with-attributes><munit-tools:with-attribute attributeName="method" whereValue="POST"/></munit-tools:with-attributes>
                <munit-tools:then-return><munit-tools:payload value='#[{{status: "OK"}}]' mediaType="application/json"/></munit-tools:then-return>
            </munit-tools:mock-when>
        </munit:behavior>
        <munit:execution>
            <munit:set-event>
                <munit:payload value='{{"processName":"{p}","errorDescription":"Test error","instanceId":"test-corr","faultType":"TEST","toAddress":"test@example.com"}}' mediaType="application/json"/>
            </munit:set-event>
            <flow-ref name="{p}-error-notification-flow"/>
        </munit:execution>
        <munit:validation>
            <munit-tools:assert-that expression="#[payload]" is="#[MunitTools::notNullValue()]"/>
        </munit:validation>
    </munit:test>
</mule>"""


def munit_main_flow(p: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<mule xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns:munit="http://www.mulesoft.org/schema/mule/munit"
    xmlns:munit-tools="http://www.mulesoft.org/schema/mule/munit-tools"
    xmlns="http://www.mulesoft.org/schema/mule/core"
    xsi:schemaLocation="
        http://www.mulesoft.org/schema/mule/core http://www.mulesoft.org/schema/mule/core/current/mule.xsd
        http://www.mulesoft.org/schema/mule/munit http://www.mulesoft.org/schema/mule/munit/current/mule-munit.xsd
        http://www.mulesoft.org/schema/mule/munit-tools http://www.mulesoft.org/schema/mule/munit-tools/current/mule-munit-tools.xsd">
    <munit:config name="{p}-main-test-suite.xml"/>
    <munit:test name="{p}-scheduler-flow-test">
        <munit:behavior>
            <munit-tools:mock-when processor="http:request">
                <munit-tools:with-attributes>
                    <munit-tools:with-attribute attributeName="method" whereValue="POST"/>
                    <munit-tools:with-attribute attributeName="doc:name" whereValue="POST Summit Authenticate"/>
                </munit-tools:with-attributes>
                <munit-tools:then-return><munit-tools:payload value='#[{{jwtToken: "test-jwt"}}]' mediaType="application/json"/></munit-tools:then-return>
            </munit-tools:mock-when>
            <munit-tools:mock-when processor="http:request">
                <munit-tools:with-attributes><munit-tools:with-attribute attributeName="doc:name" whereValue="GET Source Fetch Records"/></munit-tools:with-attributes>
                <munit-tools:then-return><munit-tools:payload value='#[&lt;?xml version="1.0"?&gt;&lt;wd:Report_Data xmlns:wd="urn:com.source.report/SourceData"&gt;&lt;/wd:Report_Data&gt;]' mediaType="application/xml"/></munit-tools:then-return>
            </munit-tools:mock-when>
            <munit-tools:mock-when processor="http:request">
                <munit-tools:with-attributes><munit-tools:with-attribute attributeName="doc:name" whereValue="GET Summit Fetch Cost Centers Page"/></munit-tools:with-attributes>
                <munit-tools:then-return><munit-tools:payload value='#[{{data: [], metadata: {{nextPageURL: ""}}}}]' mediaType="application/json"/></munit-tools:then-return>
            </munit-tools:mock-when>
        </munit:behavior>
        <munit:execution>
            <flow-ref name="{p}-scheduler-flow"/>
        </munit:execution>
        <munit:validation>
            <munit-tools:assert-that expression="#[vars.processName]" is="#[MunitTools::notNullValue()]"/>
        </munit:validation>
    </munit:test>
</mule>"""


MULE_ARTIFACT_JSON = '''{{
    "minMuleVersion": "4.9.0",
    "javaSpecificationVersions": ["17"]
}}'''

APPLICATION_TYPES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!-- Application types scaffold -->
<types/>"""

LOG4J2_TEST_XML = """<?xml version="1.0" encoding="utf-8"?>
<Configuration>
    <Appenders>
        <Console name="Console" target="SYSTEM_OUT">
            <PatternLayout pattern="%-5p %d [%t] %c: %m%n"/>
        </Console>
    </Appenders>
    <Loggers>
        <AsyncRoot level="INFO"><AppenderRef ref="Console"/></AsyncRoot>
    </Loggers>
</Configuration>"""


def generate_project(
    process_name: str,
    out_dir,
    cron: str = "0 0 18 * * ?",
    tz: str = "America/Chicago",
    scheduler_prefix: str = "scheduler",
    contract_content: str = "",
    contract_is_raml: bool = False,
    ir_proc=None,
):
    """
    Write a MuleSoft project whose structure is driven entirely by the IR.

    The process_classifier analyses ir_proc and decides:
      - Which integration pattern this process follows
        (SCHEDULER_SYNC / SCHEDULER_EXTRACT / SCHEDULER_NOTIFY /
         HTTP_SYNC / HTTP_TRANSFORM / UNKNOWN)
      - Which flows to generate — only what the IR actually needs
      - Which YAML config sections to include
      - Which HTTP request-configs to add to globalConfig

    A simple HTTP transform process will NOT get authenticate-flow,
    fetch-workday-flow, sync-flow etc.
    A scheduler-sync process will NOT get an HTTP listener config.

    ir_proc: ProcessModel — when supplied drives all decisions.
             Falls back to SCHEDULER_SYNC (backwards-compatible) when absent.
    """
    from pathlib import Path as _Path
    from boomi_mule_converter.targets.mulesoft.generators.process_classifier import (
        classify, ProcessPattern, ClassificationResult,
        _scheduler_sync_flows, _scheduler_sync_configs, _scheduler_sync_http_configs,
    )

    p = _safe(process_name)
    s = scheduler_prefix

    # ── 1. Classify the process ───────────────────────────────────────────────
    if ir_proc is not None:
        clf = classify(ir_proc)
    else:
        clf = ClassificationResult(
            pattern=ProcessPattern.SCHEDULER_SYNC,
            confidence=0.5,
            reasons=["No IR provided — defaulting to SCHEDULER_SYNC"],
            flows_to_generate=_scheduler_sync_flows(
                True, False, True, False, True, True, p),
            config_sections=_scheduler_sync_configs(True, True),
            http_configs=_scheduler_sync_http_configs(True),
            has_auth=True, has_pagination=False, has_foreach=True,
            has_error_dump=True, has_sub_flow=False,
            entity_name=p, operation_types=["UPDATE", "CREATE"],
        )

    # ── 2. Extract IR field metadata and derive generic variable names ─────────
    if ir_proc is not None:
        entity    = ir_proc.entity_name or p
        mappings  = ir_proc.field_mappings or []
        # Key field = first FieldMapping target field (e.g. d_code, id, workOrderId)
        key_field = mappings[0].target_field if mappings else "id"
        field_info = {
            "entity":        entity,
            "src_ns":        ir_proc.source_namespace,
            "ns_prefix":     ir_proc.namespace_prefix or "wd",
            "src_fields":    ir_proc.source_fields,
            "tgt_fields":    ir_proc.target_fields,
            "mappings":      mappings,
            "op_types":      ir_proc.operation_types,
            "ep_keys":       ir_proc.endpoint_keys,
            # IR-derived variable names — generic, no system names hardcoded
            "var_source_records":  f"source{entity}s",
            "var_target_records":  f"target{entity}sAll",
            "var_target_map":      f"target{entity}Map",
            "var_target_next":     "targetNextPage",
            "var_current_key":     "currentKey",
            "var_current_record":  "currentRecord",
            "var_key_field":       key_field,
        }
    else:
        field_info = {
            "entity": p, "src_ns": None, "ns_prefix": "wd",
            "src_fields": [], "tgt_fields": [], "mappings": [],
            "op_types": ["UPDATE", "CREATE"], "ep_keys": [],
            "var_source_records": "sourceRecords",
            "var_target_records": "targetRecordsAll",
            "var_target_map":     "targetRecordMap",
            "var_target_next":    "targetNextPage",
            "var_current_key":    "currentKey",
            "var_current_record": "currentRecord",
            "var_key_field":      "id",
        }

    # ── 3. Create directory tree ──────────────────────────────────────────────
    out   = _Path(out_dir)
    mule  = out / "src" / "main" / "mule"
    impl  = mule / "implementation"
    res   = out / "src" / "main" / "resources"
    props = res  / "properties"
    docs  = out  / "docs"
    munit = out  / "src" / "test" / "munit"
    tres  = out  / "src" / "test" / "resources"
    for d in [mule, impl, res, props, docs, munit, tres]:
        d.mkdir(parents=True, exist_ok=True)

    written = []
    def w(path, text):
        _Path(path).write_text(text, encoding="utf-8")
        written.append(_Path(path))
        return _Path(path)

    flows   = set(clf.flows_to_generate)
    pattern = clf.pattern

    # ── 4. Always-written files ───────────────────────────────────────────────
    w(out / "pom.xml",              pom_xml(p))
    w(out / "mule-artifact.json",   MULE_ARTIFACT_JSON)
    w(res / "log4j2.xml",           log4j2_xml(p))
    w(res / "application-types.xml",APPLICATION_TYPES_XML)
    w(tres / "log4j2-test.xml",     LOG4J2_TEST_XML)
    w(docs / "PATTERN_CLASSIFICATION.md", _classification_doc(clf, p))

    # ── 5. globalConfig and YAML — adaptive based on classifier ──────────────
    w(mule / "globalConfig.xml",
      global_config_adaptive(p, s, clf))
    for env in ("dev", "qa", "prod"):
        w(props / f"{env}.config.yaml",
          yaml_config_adaptive(env, p, s, clf))

    # ── 6. Contract file ──────────────────────────────────────────────────────
    if contract_content:
        if contract_is_raml:
            api_dir = res / "api"
            api_dir.mkdir(exist_ok=True)
            w(api_dir / f"{p}.raml", contract_content)
        else:
            w(docs / "PROCESS_DOCUMENTATION.md", contract_content)

    # ── 7a. SCHEDULER patterns ────────────────────────────────────────────────
    if pattern in (ProcessPattern.SCHEDULER_SYNC,
                   ProcessPattern.SCHEDULER_EXTRACT,
                   ProcessPattern.SCHEDULER_NOTIFY):

        w(mule / f"{p}-scheduler-flow.xml", scheduler_flow(p, s, cron, tz))
        w(mule / f"{p}-main-flow.xml",      main_flow(p, clf))

        if "authenticate-flow" in flows and clf.has_auth:
            w(impl / f"{p}-authenticate-flow.xml", authenticate_flow(p))

        if "fetch-source-flow" in flows:
            w(impl / f"{p}-fetch-workday-flow.xml",
              fetch_workday_flow(p, field_info))

        if "sub-system-flow" in flows and clf.has_sub_flow:
            w(impl / f"{p}-summit-ai-flow.xml", summit_ai_flow(p, field_info))

        if "fetch-target-flow" in flows:
            w(impl / f"{p}-fetch-target-flow.xml", fetch_target_flow(p, field_info))

        if "sync-flow" in flows:
            w(impl / f"{p}-sync-flow.xml", sync_flow(p, field_info))

        if "update-flow" in flows and "UPDATE" in clf.operation_types:
            w(impl / f"{p}-update-flow.xml", update_flow(p, field_info))

        if "create-flow" in flows and "CREATE" in clf.operation_types:
            w(impl / f"{p}-create-flow.xml", create_flow(p, field_info))

        if "push-flow" in flows:
            w(impl / f"{p}-push-flow.xml", generic_push_flow(p, field_info))

        if "prepare-notification-flow" in flows:
            w(impl / f"{p}-prepare-notification-flow.xml",
              generic_prepare_notification_flow(p))
            # Write accompanying DWL file
            dwl_dir = out_dir / "src" / "main" / "resources" / "dwl"
            dwl_dir.mkdir(parents=True, exist_ok=True)
            (dwl_dir / f"{p}-prepare-notification.dwl").write_text(
                f"%dw 2.0\noutput application/json\n---\n{{\n"
                f"  processName : vars.processName default \"{p}\",\n"
                f"  generatedAt : now() as String,\n"
                f"  records     : vars.sourceRecords default [],\n"
                f"  recordCount : sizeOf(vars.sourceRecords default [])\n}}"
            )

        if "sftp-error-flow" in flows and clf.has_error_dump:
            w(impl / f"{p}-sftp-error-flow.xml", sftp_error_flow(p))

        if "error-notification-flow" in flows:
            w(impl / f"{p}-error-notification-flow.xml",
              error_notification_flow(p))

        if "update-last-run-flow" in flows:
            w(impl / f"{p}-update-last-run-flow.xml", update_last_run_flow(p))

        # MUnit — only for flows that were actually generated
        if "update-flow" in flows and "UPDATE" in clf.operation_types:
            w(munit / f"{p}-update-flow-test-suite.xml",   munit_update_flow(p))
        if "sftp-error-flow" in flows and clf.has_error_dump:
            w(munit / f"{p}-sftp-error-flow-test-suite.xml", munit_sftp_flow(p))
        if "error-notification-flow" in flows:
            w(munit / f"{p}-error-notification-flow-test-suite.xml",
              munit_error_notification_flow(p))
        w(munit / f"{p}-main-test-suite.xml", munit_main_flow(p))

    # ── 7b. HTTP patterns ─────────────────────────────────────────────────────
    elif pattern in (ProcessPattern.HTTP_SYNC,
                     ProcessPattern.HTTP_TRANSFORM):

        w(mule / f"{p}-api-main-flow.xml", http_main_flow(p, field_info))

        if "authenticate-flow" in flows and clf.has_auth:
            w(impl / f"{p}-authenticate-flow.xml", authenticate_flow(p))

        if "process-flow" in flows:
            w(impl / f"{p}-process-flow.xml",
              generic_process_flow(p, field_info))

        if "transform-flow" in flows:
            w(impl / f"{p}-transform-flow.xml",
              generic_transform_flow(p, field_info))

        w(impl / f"{p}-error-handler-flow.xml", error_notification_flow(p))

        w(munit / f"{p}-main-test-suite.xml", munit_main_flow(p))
        w(munit / f"{p}-error-notification-flow-test-suite.xml",
          munit_error_notification_flow(p))

    # ── 7c. UNKNOWN fallback scaffold ─────────────────────────────────────────
    else:
        w(mule / f"{p}-main-flow.xml",       main_flow(p))
        w(impl / f"{p}-error-handler-flow.xml", error_notification_flow(p))
        w(munit / f"{p}-main-test-suite.xml", munit_main_flow(p))

    return written


# ── Adaptive globalConfig ─────────────────────────────────────────────────────

def global_config_adaptive(p: str, s: str, clf) -> str:
    """IR-driven globalConfig. All names from classifier. No hardcoded system names."""
    header = '<?xml version="1.0" encoding="UTF-8"?>'
    xmlns = (
        '<mule xmlns:http="http://www.mulesoft.org/schema/mule/http"'
        ' xmlns:os="http://www.mulesoft.org/schema/mule/os"'
        ' xmlns:ee="http://www.mulesoft.org/schema/mule/ee/core"'
        ' xmlns="http://www.mulesoft.org/schema/mule/core"'
        ' xmlns:doc="http://www.mulesoft.org/schema/mule/documentation"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xsi:schemaLocation="http://www.mulesoft.org/schema/mule/core'
        ' http://www.mulesoft.org/schema/mule/core/current/mule.xsd'
        ' http://www.mulesoft.org/schema/mule/http'
        ' http://www.mulesoft.org/schema/mule/http/current/mule-http.xsd'
        ' http://www.mulesoft.org/schema/mule/os'
        ' http://www.mulesoft.org/schema/mule/os/current/mule-os.xsd">'
    )
    parts = [header, xmlns, ""]
    if clf.has_auth:
        parts.append(
            f'    <os:object-store name="{p}-cache" persistent="true"'
            f' doc:name="{p} cache"/>'
        )
    CONFIG_PROP_MAP = {
        # Generic names — work for any integration, any source/target system
        "HTTP_Request_configuration":            "source",
        "HTTP_Request_configuration-summitApex": "target.apex",
        "HTTP_Request_configuration_summitai":   "target.ai",
        "HTTP_Request_configuration_SFTP":       "sftp",
        "HTTP_Request_configuration_email":      "http.email",
        "HTTP_Request_configuration_target":     "target",
        "HTTP_Request_configuration_downstream": "downstream",
        "HTTP_Request_configuration_source":     "source",
        "HTTP_Request_configuration_auth":       "auth",
        "HTTP_Request_configuration_notify":     "notify",
    }
    reconnect = (
        "            <reconnection>"
        "<reconnect frequency=\"20000\"/></reconnection>"
    )
    for cfg in clf.http_configs:
        prop = CONFIG_PROP_MAP.get(
            cfg,
            cfg.lower().replace("http_request_configuration","").strip("_") or "source"
        )
        parts += [
            f'    <http:request-config name="{cfg}" doc:name="{cfg}">',
            f'        <http:request-connection host="${{{prop}.host}}"'
            f' port="${{{prop}.port}}" protocol="HTTPS">',
            reconnect,
            "        </http:request-connection>",
            "    </http:request-config>",
            "",
        ]
    parts.append("</mule>")
    return "\n".join(parts)


def yaml_config_adaptive(env: str, p: str, s: str, clf) -> str:
    """Adaptive YAML config derived from IR classifier. No hardcoded system names."""
    return _minimal_yaml_config(env, p, s, clf)


def _minimal_yaml_config(env: str, p: str, s: str, clf) -> str:
    """YAML config from classifier signals only. No Workday/Summit hardcodes."""
    secs = set(clf.config_sections)
    entity = clf.entity_name or p
    err_prefix = "".join(w.capitalize() for w in entity.split()) + "Errors"
    cron = {"dev":"0 0 18 * * ?","qa":"0 0 20 * * ?","prod":"0 0 22 * * ?"}.get(env,"0 0 18 * * ?")
    U = env.upper()
    out = [
        f"# {p} -- {U} environment",
        f"# Pattern: {clf.pattern.value} | Dell Boomi → Mule 4 Accelerator",
        "# Replace all PLACEHOLDER values before deployment.",
        "",
    ]
    if "source" in secs:
        out += ["source:",
            f"  host: PLACEHOLDER_{U}_SOURCE_HOST",
            '  port: "443"', '  protocol: "HTTPS"',
            f"  path: /api/{p}",
            f"  client_id: PLACEHOLDER_{U}_SOURCE_CLIENT_ID",
            f"  client_secret: PLACEHOLDER_{U}_SOURCE_CLIENT_SECRET", ""]
    if "target" in secs:
        out += ["target:",
            f"  host: PLACEHOLDER_{U}_TARGET_HOST",
            '  port: "443"', '  protocol: "HTTPS"',
            f"  path: /api/{p}", '  pageLimit: "1000"',
            f"  client_id: PLACEHOLDER_{U}_TARGET_CLIENT_ID",
            f"  client_secret: PLACEHOLDER_{U}_TARGET_CLIENT_SECRET", ""]
    if "auth" in secs:
        out += ["auth:", "  path: /api/authenticate", "  token_ttl_minutes: 40", ""]
    if "os" in secs:
        out += ["os:", f"  auth.key: {p}-auth-token", f"  lastrun.key: {p}-last-run", ""]
    if "scheduler" in secs:
        out += ["scheduler:", f"  {p}:",
            f'    cron: "{cron}"  # override with actual schedule',
            '    Timezone: "America/Chicago"  # override with actual timezone', ""]
    if "email" in secs or "error" in secs:
        out += ["http:", "  email:", '    protocol: "HTTPS"',
            f"    host: PLACEHOLDER_{U}_EMAIL_HOST", '    port: "443"',
            "    path: /api/email",
            f"    toAddress: ops-alerts-{env}@company.com",
            f"    client_id: PLACEHOLDER_{U}_EMAIL_CLIENT_ID",
            f"    client_secret: PLACEHOLDER_{U}_EMAIL_CLIENT_SECRET", ""]
    if "sftp" in secs:
        out += ["sftp:", '  protocol: "HTTPS"',
            f"  host: PLACEHOLDER_{U}_SFTP_HOST", '  port: "443"',
            f"  path: /errors/{err_prefix}",
            f"  client_id: PLACEHOLDER_{U}_SFTP_CLIENT_ID",
            f"  client_secret: PLACEHOLDER_{U}_SFTP_CLIENT_SECRET", ""]
    if "api" in secs:
        out += ["http:", "  port: 8081", f"  basePath: /api/{p}", ""]
    if "notification" in secs:
        out += ["notification:", f"  host: PLACEHOLDER_{U}_NOTIFY_HOST",
            "  path: /api/notify", f"  toAddress: ops-alerts-{env}@company.com", ""]
    return "\n".join(out)

def generic_push_flow(p: str, field_info: dict = None) -> str:
    """One-way push flow for SCHEDULER_EXTRACT pattern."""
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_post_payload_dw
    fi  = field_info or {}
    dw  = build_post_payload_dw(fi)
    ns  = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    ent = fi.get("entity") or p
    return (
        ns + f"""

    <!-- Push flow: build payload from source data and POST to target -->
    <flow name="{p}-push-flow" doc:id="{_uid('push')}">
        <logger level="INFO" doc:name="Push Start" doc:id="{_uid('lps')}"
            message="[{p}-push-flow] Processing #[sizeOf(vars.sourceRecords default [])] records"/>
        <foreach collection="#[vars.sourceRecords default []]"
                 doc:name="For Each Record" doc:id="{_uid('fe')}">
            <ee:transform doc:name="Build Payload" doc:id="{_uid('bpl')}">
                <ee:message>
                    <ee:set-payload><![CDATA[""" + dw + f"""]]></ee:set-payload>
                </ee:message>
            </ee:transform>
            <http:request method="POST" doc:name="POST to Target"
                doc:id="{_uid('hpost')}" config-ref="HTTP_Request_configuration_target"
                path="${{target.path}}" responseTimeout="60000">
                <http:headers><![CDATA[#[{{
    "Content-Type": "application/json",
    "x-correlation-id": correlationId
}}]]]></http:headers>
            </http:request>
        </foreach>
        <logger level="INFO" doc:name="Push End" doc:id="{_uid('lpe')}"
            message="[{p}-push-flow] Done"/>
    </flow>

</mule>"""
    )


def generic_prepare_notification_flow(p: str) -> str:
    """Build notification payload for SCHEDULER_NOTIFY pattern."""
    ns = mule_file(SCHEMA_EE)
    return (
        ns + f"""

    <!-- Prepare notification: format data for outbound send -->
    <flow name="{p}-prepare-notification-flow" doc:id="{_uid('pnf')}">
        <logger level="INFO" doc:name="Prepare Start" doc:id="{_uid('lpns')}"
            message="[{p}-prepare-notification-flow] Preparing notification"/>
        <ee:transform doc:name="Build Notification Payload" doc:id="{_uid('bnp')}"><ee:message><ee:set-payload resource="dwl/{p}-prepare-notification.dwl"/></ee:message></ee:transform>
        <logger level="INFO" doc:name="Prepare End" doc:id="{_uid('lpne')}"
            message="[{p}-prepare-notification-flow] Payload ready"/>
    </flow>

</mule>"""
    )


def http_main_flow(p: str, field_info: dict = None) -> str:
    """Main flow for HTTP_SYNC and HTTP_TRANSFORM patterns."""
    fi  = field_info or {}
    ent = fi.get("entity") or p
    ns  = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    uid_main = _uid('main'); uid_list = _uid('list'); uid_oep = _uid('oep')
    uid_bep  = _uid('bep');  uid_lme  = _uid('lme')
    return (
        ns + f"""

    <!-- HTTP API main flow for {ent} -->
    <flow name="{p}-api-main-flow" doc:id="{uid_main}">
        <http:listener doc:name="HTTP Listener" doc:id="{uid_list}"
            config-ref="HTTP_Listener_config" path="/api/{p}/*">
            <http:response statusCode="#[vars.httpStatus default 200]"/>
            <http:error-response statusCode="#[vars.httpStatus default 500]"/>
        </http:listener>
        <logger level="INFO" doc:name="Request Received" doc:id="{uid_lme}"
            message='#[%dw 2.0 output application/json --- {{method: attributes.method, path: attributes.requestPath, correlationId: correlationId}}]'/>
        <try doc:name="Try" doc:id="{_uid('try')}">
            <flow-ref name="{p}-process-flow" doc:name="Process"
                doc:id="{_uid('frp')}"/>
            <error-handler>
                <on-error-propagate type="ANY" doc:name="On Error"
                    doc:id="{uid_oep}">
                    <ee:transform doc:name="Build Error Response"
                        doc:id="{uid_bep}">
                        <ee:message>
                            <ee:set-payload><![CDATA[%dw 2.0
output application/json
---
{{
  error       : error.description,
  errorType   : error.errorType.identifier,
  correlationId: correlationId
}}]]></ee:set-payload>
                        </ee:message>
                        <ee:variables>
                            <ee:set-variable variableName="httpStatus">
                                <![CDATA[%dw 2.0 output application/java --- 500]]>
                            </ee:set-variable>
                        </ee:variables>
                    </ee:transform>
                </on-error-propagate>
            </error-handler>
        </try>
    </flow>

</mule>"""
    )


def generic_process_flow(p: str, field_info: dict = None) -> str:
    """Process flow stub for HTTP_SYNC pattern."""
    fi  = field_info or {}
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_post_payload_dw
    dw  = build_post_payload_dw(fi)
    ns  = mule_file(SCHEMA_HTTP, SCHEMA_EE)
    return (
        ns + f"""

    <!-- Process flow: call downstream system and return result -->
    <flow name="{p}-process-flow" doc:id="{_uid('procf')}">
        <logger level="INFO" doc:name="Process Start" doc:id="{_uid('lprs')}"
            message="[{p}-process-flow] Processing request"/>
        <ee:transform doc:name="Build Request" doc:id="{_uid('bdr')}">
            <ee:message>
                <ee:set-payload><![CDATA[""" + dw + f"""]]></ee:set-payload>
            </ee:message>
        </ee:transform>
        <http:request method="POST" doc:name="Call Downstream"
            doc:id="{_uid('hds')}" config-ref="HTTP_Request_configuration_downstream"
            path="${{target.path}}" responseTimeout="60000">
            <http:headers><![CDATA[#[{{
    "Content-Type"    : "application/json",
    "x-correlation-id": correlationId
}}]]]></http:headers>
        </http:request>
        <logger level="INFO" doc:name="Process End" doc:id="{_uid('lpre')}"
            message="[{p}-process-flow] Downstream responded #[attributes.statusCode]"/>
    </flow>

</mule>"""
    )


def generic_transform_flow(p: str, field_info: dict = None) -> str:
    """Transform flow for HTTP_TRANSFORM pattern — no downstream call."""
    fi  = field_info or {}
    from boomi_mule_converter.targets.mulesoft.generators._flow_helpers import build_post_payload_dw
    dw  = build_post_payload_dw(fi)
    ns  = mule_file(SCHEMA_EE)
    return (
        ns + f"""

    <!-- Transform flow: map input payload to output format -->
    <flow name="{p}-transform-flow" doc:id="{_uid('trf')}">
        <logger level="INFO" doc:name="Transform Start" doc:id="{_uid('lts')}"
            message="[{p}-transform-flow] Transforming payload"/>
        <ee:transform doc:name="Transform Payload" doc:id="{_uid('tp')}">
            <ee:message>
                <ee:set-payload><![CDATA[""" + dw + f"""]]></ee:set-payload>
            </ee:message>
        </ee:transform>
        <logger level="INFO" doc:name="Transform End" doc:id="{_uid('lte')}"
            message="[{p}-transform-flow] Done"/>
    </flow>

</mule>"""
    )


# ── Classification doc ────────────────────────────────────────────────────────

def _classification_doc(clf, p: str) -> str:
    """Write PATTERN_CLASSIFICATION.md — explains why each flow was generated."""
    ALL_POSSIBLE = [
        "scheduler-flow", "main-flow", "api-main-flow",
        "authenticate-flow", "fetch-source-flow", "fetch-target-flow",
        "sync-flow", "update-flow", "create-flow",
        "push-flow", "sub-system-flow", "sftp-error-flow",
        "error-notification-flow", "update-last-run-flow",
        "prepare-notification-flow", "process-flow", "transform-flow",
    ]
    not_gen = [f for f in ALL_POSSIBLE if f not in clf.flows_to_generate]
    lines = [
        "# Pattern Classification Report",
        f"Dell Boomi → Mule 4 Accelerator -- process: {p}",
        f"## Detected pattern: `{clf.pattern.value}`",
        f"**Confidence:** {clf.confidence * 100:.0f}%",
        "## Why this pattern was chosen",
        *[f"- {r}" for r in clf.reasons], "",
        "## Flows generated (only what this process needs)",
        *[f"- `{f}`" for f in clf.flows_to_generate], "",
        "## Flows skipped (not applicable to this pattern)",
        *[f"- `{f}`" for f in not_gen], "",
        "## Config sections included",
        *[f"- `{c}`" for c in clf.config_sections], "",
        "## IR signals",
        f"- Entity: `{clf.entity_name}`",
        f"- Operation types: `{clf.operation_types}`",
        f"- Has auth/token caching: `{clf.has_auth}`",
        f"- Has foreach loop: `{clf.has_foreach}`",
        f"- Has pagination: `{clf.has_pagination}`",
        f"- Has error dump (SFTP/email): `{clf.has_error_dump}`",
        f"- Has sub-process reference: `{clf.has_sub_flow}`",
        "",
        "> This file is auto-generated. It documents exactly why the",
        "> accelerator chose this flow set for your Boomi process.",
    ]
    return "\n".join(lines)
