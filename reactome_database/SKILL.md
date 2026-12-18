---
name: reactome-database-visualize
description: >-
  Query Reactome pathway knowledgebase, perform gene/protein pathway overrepresentation
  and expression analyses, trace reaction mechanisms, navigate biological hierarchies,
  and export high-resolution pathway diagrams.
---

# Reactome Database & Pathway Visualization Skill

The `reactome-database-visualize` skill provides a comprehensive CLI and workflow toolkit for interacting with Reactome's public knowledgebase via its **Analysis Service** (`https://reactome.org/AnalysisService`) and **Content Service** (`https://reactome.org/ContentService`).

---

## Core Capabilities

1. **Pathway Overrepresentation & Enrichment Analysis**:
   - Analyze single identifiers or batch lists of gene symbols, UniProt IDs, Ensembl IDs, or ChEBI compounds.
   - Compute overrepresentation statistics (p-values, False Discovery Rate / FDR).
   - Project orthologies across model organisms.
2. **Analysis Token Management & Retrieval**:
   - Reactome caches analysis results for **7 days** with a unique analysis token.
   - Retrieve filtered pathway lists, unmapped entities, binned statistical distributions, or download full results without re-running compute.
3. **Biological Hierarchy & Entity Tracing**:
   - Query pathway ancestor trees, sub-events, complexes, and reaction participants (catalysts, inputs, outputs).
   - Trace cross-references (UniProt, Ensembl, NCBI, RefSeq, ChEBI, GO, Reactome Stable IDs).
4. **Pathway & Reaction Diagram Visualization**:
   - Render and export publication-ready pathway and reaction diagrams in PNG, SVG, JPG, or GIF formats.
   - Highlight specific genes, complexes, or hit entities on pathway diagrams using `--highlight`.

---

## Prerequisites & Execution Rules

### Environment & Tool Execution
- **Python Version**: `>= 3.10`
- **Execution**: Run with `uv run` to manage inline dependencies (`polite-http`):
  ```bash
  uv run reactome_database/scripts/reactome_analysis.py <command> [options] --output <file>
  ```

### Licensing & Compliance Check
- Reactome data and web services are freely available under Creative Commons Attribution 4.0 International (CC BY 4.0).
- Before making API calls, the CLI validates `.licenses/reactome_database_LICENSE.txt` in the workspace root. If missing, it displays terms and generates the license record automatically.

### Output File Policy
- All commands that produce data **require** the `--output <filepath>` parameter. Output is written directly to disk to conserve LLM context window tokens.
- If an output file exceeds **100,000 bytes (100 KB)**, the CLI outputs a warning reminder to inspect fields using `jq` or targeted scripts rather than loading the entire file.

---

## Biological Reference Guide

### Supported Species & Taxon IDs
- **Default Species**: *Homo sapiens* (NCBI Taxon ID: `9606`)
- Model organisms:
  - *Mus musculus* (House mouse): `10090`
  - *Rattus norvegicus* (Rat): `10116`
  - *Drosophila melanogaster* (Fruit fly): `7227`
  - *Caenorhabditis elegans* (Nematode): `6239`
  - *Danio rerio* (Zebrafish): `7955`
  - *Saccharomyces cerevisiae* (Baker's yeast): `4932`
  - *Arabidopsis thaliana* (Thale cress): `3702`

### Common Top-Level Human Pathways
- `R-HSA-162582`: Signal Transduction
- `R-HSA-109581`: Apoptosis / Programmed Cell Death
- `R-HSA-168256`: Immune System
- `R-HSA-69278`: Cell Cycle (Mitotic Cell Cycle)
- `R-HSA-1430728`: Metabolism
- `R-HSA-73894`: DNA Repair
- `R-HSA-5357801`: Programmed Cell Death

---

## Standard Workflows & Recipes

### 1. Multi-Step Gene Enrichment Recipe
When given a list of candidate genes or differentially expressed genes (DEGs):

1. **Run Overrepresentation Analysis**:
   ```bash
   uv run reactome_database/scripts/reactome_analysis.py analyze \
     --data "TP53,BRCA1,EGFR,MYC,PTEN,RB1,CDKN2A" \
     --fdr 0.05 \
     --output /tmp/enrichment.json
   ```
2. **Inspect Enriched Pathways**:
   Check the analysis summary and extract top significant pathways:
   ```bash
   jq '.pathways[] | {stId, name, entities: .entities.fdr}' /tmp/enrichment.json
   ```
3. **Capture Token**:
   Save the `summary.token` from `/tmp/enrichment.json` to perform downstream filtering without re-running analysis:
   ```bash
   TOKEN=$(jq -r '.summary.token' /tmp/enrichment.json)
   ```
4. **Export Pathway Diagram with Highlighted Hits**:
   Render the pathway diagram and highlight user hits:
   ```bash
   uv run reactome_database/scripts/reactome_analysis.py diagram \
     --id R-HSA-69278 \
     --highlight "TP53,RB1" \
     --format png \
     --output /tmp/cell_cycle_diagram.png
   ```

### 2. Tracing Reaction Participants & Complexes
To understand the molecular mechanism of a specific reaction:
```bash
uv run reactome_database/scripts/reactome_analysis.py participants \
  --id R-HSA-6804754 \
  --output /tmp/participants.json
```

### 3. Searching Reactome by Name or Term
Search for pathways, reactions, or chemicals:
```bash
uv run reactome_database/scripts/reactome_analysis.py search \
  --query "glucose metabolism" \
  --species-name "Homo sapiens" \
  --rows 10 \
  --output /tmp/search_results.json
```

### 4. Generating Interactive Web UI Dashboard
Generate a standalone HTML dashboard with Light/Dark/System theme controls, statistical charts, sortable pathways tables, and embedded diagrams:
```bash
uv run reactome_database/scripts/reactome_analysis.py dashboard \
  --input /tmp/enrichment.json \
  --diagram /tmp/cell_cycle_diagram.png \
  --output /tmp/pathway_dashboard.html
```

---

## Reference Documentation
- Full API Endpoint Catalog: [api_reference.md](references/api_reference.md)
- Academic BibTeX Citation: [citation.bib](references/citation.bib)
