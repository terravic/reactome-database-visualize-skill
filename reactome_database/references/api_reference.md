# Reactome API Reference

This reference describes the Reactome REST API endpoints used by the `reactome-database-visualize` skill. Reactome provides two primary services:
1. **Analysis Service**: `https://reactome.org/AnalysisService` — Pathway overrepresentation, expression analysis, token-based result retrieval, identifier mapping, and report generation.
2. **Content Service**: `https://reactome.org/ContentService` — Biological entity queries, reaction mechanisms, complex/set membership, pathway hierarchies, text search, and diagram exports.

---

## 1. Database Information

Endpoints providing database status, schema version, and database name.

| Subcommand | Method | Service | Endpoint Path | Description | Output Wrap |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `db-name` | `GET` | Analysis | `/database/name` | Name of the active database instance. | `{"database_name": "..."}` |
| `db-version` | `GET` | Analysis | `/database/version` | Current release version number of Reactome. | `{"database_version": "..."}` |

---

## 2. Single Identifier Analysis

Performs rapid overrepresentation and pathway mapping for a single identifier or gene symbol.

| Subcommand | Method | Service | Endpoint Path | Parameters | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `identifier` | `GET` | Analysis | `/identifier/{id}` | `--id` (Required), Common flags | Map a single identifier (e.g. UniProt ID, gene symbol, Ensembl ID) to pathways. |
| `identifier-projection` | `GET` | Analysis | `/identifier/{id}/projection` | `--id` (Required), Common flags | Map identifier projecting data across orthologous species. |

---

## 3. Batch Pathway Overrepresentation & Expression Analysis

Performs high-throughput pathway enrichment analysis on lists of genes, proteins, small molecules, or expression datasets.

| Subcommand | Method | Service | Endpoint Path | Input Format | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `analyze` | `POST` | Analysis | `/identifiers/` | Text body (`--data`, `--file`) | Submit newline/comma separated identifiers for overrepresentation analysis. |
| `analyze-projection` | `POST` | Analysis | `/identifiers/projection` | Text body (`--data`, `--file`) | Submit identifiers projecting orthologies to other species. |
| `analyze-form` | `POST` | Analysis | `/identifiers/form` | Multipart file upload | Submit file via multipart form-data. |
| `analyze-form-projection` | `POST` | Analysis | `/identifiers/form/projection` | Multipart file upload | Submit multipart file with orthologous projection. |
| `analyze-url` | `POST` | Analysis | `/identifiers/url` | URL string query/body | Submit URL pointing to an identifier list or expression dataset. |
| `analyze-url-projection` | `POST` | Analysis | `/identifiers/url/projection` | URL string query/body | Submit dataset URL with orthologous projection. |

---

## 4. Token-Based Result Retrieval

Enrichment analysis creates a 7-day cached result token (`summary.token`). Use token endpoints to query specific aspects of the result.

| Subcommand | Method | Service | Endpoint Path | Key Parameters | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `token-result` | `GET` | Analysis | `/token/{token}` | `--token`, Common flags | Retrieve full pathway enrichment result for token. |
| `token-filter-species` | `GET` | Analysis | `/token/{token}/filter/species/{species_filter}` | `--token`, `--species-filter` | Filter token results by specific species ID. |
| `token-filter-pathways` | `POST` | Analysis | `/token/{token}/filter/pathways` | `--token`, `--data` | Filter token pathways by a list of pathway identifiers. |
| `token-found-all` | `POST` | Analysis | `/token/{token}/found/all` | `--token`, `--data` | Retrieve all submitted identifiers mapped across specified pathways. |
| `token-found-all-pathway` | `GET` | Analysis | `/token/{token}/found/all/{pathway}` | `--token`, `--pathway`, `--resource` | Retrieve all found identifiers for a specific pathway. |
| `token-found-entities` | `GET` | Analysis | `/token/{token}/found/entities/{pathway}` | `--token`, `--pathway`, `--resource` | Retrieve physical entities found in a specific pathway. |
| `token-found-interactors` | `GET` | Analysis | `/token/{token}/found/interactors/{pathway}` | `--token`, `--pathway`, `--resource` | Retrieve interactors found for a pathway. |
| `token-not-found` | `GET` | Analysis | `/token/{token}/notFound` | `--token` | List submitted identifiers that could not be mapped to Reactome. |
| `token-page` | `GET` | Analysis | `/token/{token}/page/{pathway}` | `--token`, `--pathway`, Common flags | Get the result page number containing a given pathway. |
| `token-binned` | `GET` | Analysis | `/token/{token}/pathways/binned` | `--token`, `--bin-size`, `--species`, `--resource` | Retrieve pathways grouped into discrete statistical bins. |
| `token-reactions-pathway` | `GET` | Analysis | `/token/{token}/reactions/{pathway}` | `--token`, `--pathway`, `--resource` | List reactions in a pathway matching the dataset. |
| `token-reactions-pathways` | `POST` | Analysis | `/token/{token}/reactions/pathways` | `--token`, `--resource`, `--data` | List reactions across multiple pathways. |
| `token-resources` | `GET` | Analysis | `/token/{token}/resources` | `--token` | List external reference resources available in the analysis token. |

---

## 5. Download Analysis Results

Direct download endpoints for full results in JSON, GZIP, or CSV tabular formats.

| Subcommand | Method | Service | Endpoint Path | Content-Type / Format |
| :--- | :--- | :--- | :--- | :--- |
| `download-result` | `GET` | Analysis | `/download/{token}/result.json` | JSON format result dump. |
| `download-result-gz` | `GET` | Analysis | `/download/{token}/result.json.gz` | Gzipped JSON binary dump. |
| `download-found` | `GET` | Analysis | `/download/{token}/entities/found/{resource}/{filename}.csv` | CSV of found entities (`--resource`, `--filename`). |
| `download-not-found` | `GET` | Analysis | `/download/{token}/entities/notfound/{filename}.csv` | CSV of unmapped entities (`--filename`). |
| `download-pathways` | `GET` | Analysis | `/download/{token}/pathways/{resource}/{filename}.csv` | CSV of enriched pathways (`--resource`, `--filename`). |

---

## 6. Identifier Mapping

Map identifiers across external databases to Reactome internal physical entities and pathways.

| Subcommand | Method | Service | Endpoint Path | Input Source |
| :--- | :--- | :--- | :--- | :--- |
| `mapping` | `POST` | Analysis | `/mapping/` | Plain text identifier list |
| `mapping-projection` | `POST` | Analysis | `/mapping/projection` | Plain text identifier list with orthology projection |
| `mapping-form` | `POST` | Analysis | `/mapping/form` | Multipart file upload |
| `mapping-form-projection` | `POST` | Analysis | `/mapping/form/projection` | Multipart file upload with orthology projection |
| `mapping-url` | `POST` | Analysis | `/mapping/url` | URL string |
| `mapping-url-projection` | `POST` | Analysis | `/mapping/url/projection` | URL string with orthology projection |

---

## 7. Import JSON Results

Import precomputed or external analysis JSON data into Reactome's analysis caching engine.

| Subcommand | Method | Service | Endpoint Path | Input Type |
| :--- | :--- | :--- | :--- | :--- |
| `import-json` | `POST` | Analysis | `/import/` | JSON string body |
| `import-form` | `POST` | Analysis | `/import/form` | Multipart JSON file upload |
| `import-url` | `POST` | Analysis | `/import/url` | URL string |

---

## 8. PDF Report Generation

Generate formatted pathway analysis summary reports in PDF format.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `report` | `GET` | Analysis | `/report/{token}/{species}/{filename}.pdf` | `--token`, `--species` (default: "Homo sapiens"), `--filename` (default: "report") |

---

## 9. Species Comparison

Compare pathway coverage between *Homo sapiens* and target species.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `species-comparison` | `GET` | Analysis | `/species/homoSapiens/{species_id}` | `--species-id` (Required, e.g. 4932 for Yeast), Common flags |

---

## 10. Reaction Participants (Content Service)

Retrieve reaction inputs, outputs, catalysts, and physical entities participating in biochemical reactions.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `participants` | `GET` | Content | `/data/participants/{id}` | `--id` (Reaction Stable ID) |
| `participating-entities` | `GET` | Content | `/data/participants/{id}/participatingPhysicalEntities` | `--id` (Reaction Stable ID) |

---

## 11. Complex & Set Membership (Content Service)

Inspect macromolecular complexes and defined sets to discover parent assemblies and component entities.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `component-of` | `GET` | Content | `/data/entity/{id}/componentOf` | `--id` (Physical Entity Stable ID) |

---

## 12. Pathway Hierarchy Navigation (Content Service)

Navigate top-level biological hierarchies, ancestral trees, sub-pathways, and events.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `event-ancestors` | `GET` | Content | `/data/event/{id}/ancestors` | `--id` (Event/Pathway Stable ID) |
| `contained-events` | `GET` | Content | `/data/pathway/{id}/containedEvents` | `--id` (Pathway Stable ID) |
| `top-pathways` | `GET` | Content | `/data/pathways/top/{species_name}` | `--species-name` (default: "Homo sapiens") |
| `low-pathways` | `GET` | Content | `/data/pathways/low/entity/{id}` | `--id` (Physical Entity Stable ID) |

---

## 13. Entry Queries, Cross-References & Search (Content Service)

Query full database objects, fetch cross-references, or execute faceted text search across Reactome.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `query` | `GET` | Content | `/data/query/{id}` | `--id` (Reactome ID or Stable ID) |
| `xref-mapping` | `GET` | Content | `/references/mapping/{id}/xrefs` | `--id` (Database Identifier) |
| `xref-mapping-batch` | `POST` | Content | `/references/mapping/xrefs` | `--data` (Identifiers list) |
| `search` | `GET` | Content | `/search/query` | `--query`, `--species-name`, `--types`, `--cluster`, `--start`, `--rows` |

---

## 14. Diagram Exporters (Content Service / Diagrams)

Export graphical representations of pathway diagrams or reactions in raster (PNG, JPG, GIF) or vector (SVG) formats.

| Subcommand | Method | Service | Endpoint Path | Parameters |
| :--- | :--- | :--- | :--- | :--- |
| `diagram` | `GET` | Content | `/exporter/diagram/{id}.{format}` | `--id`, `--format` (png, svg, jpg, gif), `--highlight` (flagged entity IDs), `--quality` (1-10) |
| `reaction-diagram` | `GET` | Content | `/exporter/reaction/{id}.{format}` | `--id`, `--format` (png, svg, jpg, gif), `--quality` (1-10) |

---

## 15. Interactive UI Dashboard

Generates standalone, responsive HTML/CSS/JS visual dashboards featuring Light/Dark/System theme controls, $-\log_{10}(\text{FDR})$ statistical charts, sortable data tables, and embedded diagram viewers.

| Subcommand | Method | Service | Output Format | Key Parameters | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `dashboard` | Local | Client Generator | Standalone HTML | `--input` (Required JSON path), `--output` (Required HTML path), `--diagram` (Optional image), `--title` | Compile analysis JSON results and diagrams into an interactive visual dashboard. |
