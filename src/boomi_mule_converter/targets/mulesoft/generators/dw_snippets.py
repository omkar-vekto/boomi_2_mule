"""
dw_snippets.py
==============
Single source of truth for shared DataWeave text embedded in generated XML.
Every pattern here is validated line-for-line against the final production
MuleSoft project (workday-summit-costcenter-prc-api-main).

Fix here -> all generated flows updated automatically.
"""

_Q = chr(34)   # double-quote character
_BS = chr(92)  # backslash

# ── per-record error accumulator (response field) ─────────────────────────────
# Used in: update-flow (PUT error), create-flow (POST error)
# Extracts the most informative message from the causedBy chain.
# Normalises for CSV: no \n, \r, quotes, commas.
DW_ERROR_RESPONSE = (
    "( if (!(isEmpty(error.errorMessage.payload default {})))\n"
    "        (error.errorMessage.payload.errorMessage default \"\")\n"
    "        ++ (\n"
    "            if (error.errorMessage.payload.causedBy is String)\n"
    "                \" | \" ++ error.errorMessage.payload.causedBy\n"
    "            else if (error.errorMessage.payload.causedBy is Object)\n"
    "                \" | \" ++ (error.errorMessage.payload.causedBy.message default \"\")\n"
    "                ++ (\n"
    "                    if (!(isEmpty(error.errorMessage.payload.causedBy.errors default [])))\n"
    "                        \" | \" ++ (error.errorMessage.payload.causedBy.errors joinBy \" | \")\n"
    "                    else \"\"\n"
    "                )\n"
    "            else \"\"\n"
    "        )\n"
    "    else\n"
    "        error.description default \"Unknown error\"\n"
    ")\n"
    "replace \"\\n\" with \" \"\n"
    "replace \"\\r\" with \"\"\n"
    "replace \"\\\"\" with \"'\"\n"
    "replace \",\" with \" \""
)

# ── StatusCode extractor ──────────────────────────────────────────────────────
# Deep path: causedBy.error.statusCode -> errorCode -> 500
DW_STATUS_CODE = (
    "(error.errorMessage.payload.causedBy.error.statusCode"
    " default error.errorMessage.payload.errorCode default 500)"
)

# ── Request normaliser ────────────────────────────────────────────────────────
# Makes request body safe for CSV error file (no newlines, quotes, commas)
DW_REQUEST_CLEAN = (
    "((vars.currentRequest default \"\") as String) \n"
    "                       replace \"\\n\" with \" \" \n"
    "                       replace \"\\r\" with \"\" \n"
    "                       replace \"\\\"\" with \"'\" \n"
    "                       replace \",\" with \" \""
)

# ── Main-flow error description ───────────────────────────────────────────────
# Used in: main-flow on-error-propagate, sftp notification payload.
# Checks payload is Object first (different from per-record accumulator).
DW_MAIN_ERROR_DESCRIPTION = (
    "\"Flow Failed: \" ++\n"
    "    (\n"
    "      (\n"
    "        if (\n"
    "          error.errorMessage.payload is Object and\n"
    "          error.errorMessage.payload.causedBy is String\n"
    "        )\n"
    "          error.errorMessage.payload.causedBy\n"
    "\n"
    "        else if (\n"
    "          error.errorMessage.payload is Object and\n"
    "          error.errorMessage.payload.causedBy is Object\n"
    "        )\n"
    "          if (!(isEmpty(error.errorMessage.payload.causedBy.errors default [])))\n"
    "            error.errorMessage.payload.causedBy.message ++ \" | \" ++\n"
    "            (error.errorMessage.payload.causedBy.errors joinBy \" | \")\n"
    "          else\n"
    "            error.errorMessage.payload.causedBy.message\n"
    "\n"
    "        else\n"
    "          error.description default \"Unknown error\"\n"
    "      )\n"
    "      replace \"\\n\" with \" \"\n"
    "      replace \"\\r\" with \"\"\n"
    "      replace \"\\\"\" with \"'\"\n"
    "      replace \",\" with \" \"\n"
    "    )"
)
