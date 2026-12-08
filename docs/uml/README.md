# INFO 5100 Assignment 5 - Unified UML Class Diagram

**AI Power Social News Platform - Preliminary Implementation**

This revision replaces the seven separate views with **one connected class diagram on one vector PDF page**. Every production class appears exactly once. Cross-module relationships point to the original node, never a duplicated reference class. Business source code, prompts and data were not modified.

## Deliverables

- `ai_power_social_news_platform.pdf`: one large vector canvas, approximately 2608 x 766 mm. Zoom to read the full system; do not print with “fit to A4”. Text is selectable; lines and arrowheads remain vector geometry.
- `ai_power_social_news_platform.puml`: the editable, single-`@startuml` PlantUML model. Regenerating it produces the same unified model, not seven separate diagrams.
- `ai_power_social_news_platform.svg`: the same canvas as vector SVG, suitable for browser zoom.
- `explanation.txt`: the retained 186-word English module-interaction explanation.
- `source_inventory.json`: actual declarations, signatures, imports, source hashes and evidence for relationships.
- `validation.json`: page count, unique-node count, connectivity, overlap and vector checks.

## Reading the unified system

Start at **Orchestrator**, follow its solid associations to the five Agent objects, and follow each Agent's dashed input/output dependencies to the green shared data contracts. The Text Summarizer adapter connects directly to its existing TextSummarizerAgent engine. That engine connects to input normalization, context assembly, output validation and the official LLM client. Lavender Pydantic models connect to their actual consumers and their common Contract base class.

The independent `main.py` / CLI path joins the same voiceover engine; it does not invoke Orchestrator. ReviewPackage, HumanApproval and PublicationDraft connect the control layer to the external human-review decision and the Post Creator approval gate. The OpenAI SDK and its actual Responses API are shown. There are no fictional X, Gemini or video-client classes: those integrations remain future work, explicitly noted in the diagram.

Modules and models use color grouping instead of rigid package rectangles, allowing shorter cross-module routes. Conceptual source sections remain in the `.puml` comments. This is a reorganization of one graph, not a collage of the previous pages.

## Notation

| Visual | Meaning |
| --- | --- |
| Teal solid arrow | Stored, navigable association, such as `Orchestrator.text_summarizer` or `ReviewPackage.draft`. Target multiplicities follow types and model constraints. |
| Blue dashed arrow | Actual call or type dependency. `in` means parameter type; `out` means return type. These arrows point from a type's user to the type; they are not runtime data-flow arrows. |
| Purple hollow triangle | Actual inheritance: model to Contract, Contract to BaseModel, or LLMError to RuntimeError. |
| Orange `stub` / `partial` | Unimplemented business capability or a specifically described implemented subset. These are status markers, not Python abstract classes. |
| Green / lavender | Shared dataclass/TypedDict contracts / Pydantic models. |
| Blue / gray | Implementation classes / namespaces, aliases and external types. |

No composition or aggregation diamond is invented: the code does not establish exclusive ownership or coupled object lifetimes. `Pipeline = Orchestrator` is an alias, not inheritance. String IDs/URLs are values, not object associations. Notes retain implementation boundaries, validation constraints, prompt assembly, provenance handling, API settings and missing capabilities.

All explicit attributes and operations from the earlier diagram remain. Signatures omit `self`/`cls` but retain keyword-only `*`, defaults and return annotations. Class-scoped operations are underlined. Missing annotations remain absent. Field default factories and inherited/generated framework methods are summarized rather than invented as new operations. TypedDict documents JSON keys; dataclasses do not provide Pydantic validation; frozen dataclasses are not deeply immutable.

## Verification of this revision

- 37 actual production classes, with every prior attribute and operation preserved.
- 54 unique semantic nodes, including namespaces, aliases, external types/service and the two actual prompt files.
- 117 semantic relationships in one connected component; no reference-node duplicates or isolated subgraphs.
- All 63 distinct relationships from the previous artifact remain; cross-module dependencies were added from actual annotations and calls.
- 24 production Python files match the previous source snapshot by SHA-256.
- One PDF page, zero raster image objects, zero overlapping class-node rectangles.
- Every class member was checked inside its own SVG node. Full-canvas and enlarged PDF details were visually inspected for text clipping and readability.

Intersecting connectors are not junctions unless they terminate at a node. With a complete graph this dense, some crossings remain; arrowheads, line styles and labels identify each relation. The natural-size canvas retains readable text rather than shrinking the diagram to a paper preset.

## Regenerate

Use a separate documentation environment with Java, a local PlantUML JAR, Python, `svglib`, `reportlab` and `pypdf`. These are documentation dependencies, not additions to the application environment. From the project root:

```powershell
python docs/uml/build_uml.py --plantuml-jar C:/tools/plantuml.jar
```

To regenerate only the `.puml` and inventory using standard-library Python:

```powershell
python docs/uml/build_uml.py
```

An optional `--doc-deps PATH` points to preinstalled documentation libraries. Render intermediates and inspection crops stay in ignored `.render/`. The builder parses Python AST without importing the application or loading `.env`; PlantUML lays out the graph locally, and SVG-to-PDF conversion preserves vectors. No source is uploaded to a diagram service.

After future code changes, review curated call edges and inspect the layout again. AST extraction and class coverage cannot prove every behavioral relationship automatically. Syntax reference: [PlantUML class diagrams](https://plantuml.com/class-diagram).
