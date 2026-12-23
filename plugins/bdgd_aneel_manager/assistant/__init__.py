"""BDGD assistant: natural-language questions answered only from BDGD data.

Layers, from the data outwards (each one is usable without the next):

``dictionary``    ANEEL's official entity, field and code catalogue
``sql_guard``     textual checks shared by both database engines
``local_base``    downloaded geodatabase -> read-only query index
``postgres_base`` schemas already imported into PostgreSQL
``workspace``     bases in use, query results and their provenance
``tools``         the only actions offered to an AI model
``mcp_server``    the same tools for external AI clients (MCP)
``providers``     AI services used by the chat panel
``agent``         question -> tool calls -> grounded answer
``panel``         QGIS dock

Modules up to ``agent`` do not import QGIS, so they run in worker threads and
in tests without the interface.
"""
