"""Documentation only: extract actual declarations and render one connected UML canvas.

Run with Python, Java/PlantUML, svglib and reportlab in a documentation environment.
No project imports, configuration loading, model calls or business-code writes.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import textwrap

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent
PACKAGE = ROOT / "ai_power_social_news_platform"
CLASSES = {}
MODULES = {}
AUDIT = {"files": {}, "classes": {}, "functions": {}, "imports": {}, "relations": []}
SHOWN = set()


def expr(node):
    return ast.unparse(node) if node is not None else None


def signature(node):
    args = node.args
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    parts = []
    for arg, default in zip(positional, defaults):
        if arg.arg in {"self", "cls"}:
            continue
        part = arg.arg + (": " + expr(arg.annotation) if arg.annotation else "")
        if default is not None:
            part += " = " + expr(default)
        parts.append(part)
    if args.vararg:
        parts.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        parts.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        part = arg.arg + (": " + expr(arg.annotation) if arg.annotation else "")
        if default is not None:
            part += " = " + expr(default)
        parts.append(part)
    if args.kwarg:
        parts.append("**" + args.kwarg.arg)
    result = expr(node.returns)
    if result and result.startswith(("'", '"')):
        result = ast.literal_eval(result)
    return node.name + "(" + ", ".join(parts) + ")" + (" : " + result if result else "")


def inspect_source():
    for path in sorted([ROOT / "main.py", *PACKAGE.rglob("*.py")]):
        rel = path.relative_to(ROOT).as_posix()
        data = path.read_bytes()
        AUDIT["files"][rel] = hashlib.sha256(data).hexdigest()
        tree = ast.parse(data.decode("utf-8-sig"))
        MODULES[rel] = tree
        AUDIT["imports"][rel] = [{"line": n.lineno, "statement": expr(n)}
            for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                AUDIT["functions"][rel + ":" + node.name] = {
                    "line": node.lineno, "signature": signature(node)}
            if not isinstance(node, ast.ClassDef):
                continue
            fields = {}
            methods = {}
            for child in node.body:
                if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                    fields[child.target.id] = {"type": expr(child.annotation), "line": child.lineno}
                    if isinstance(child.value, (ast.Constant, ast.Tuple)):
                        fields[child.target.id]["default"] = expr(child.value)
                if isinstance(child, ast.FunctionDef):
                    methods[child.name] = {"signature": signature(child), "line": child.lineno,
                        "stub": any(isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)
                            and expr(n.exc.func) == "NotImplementedError" for n in ast.walk(child)),
                        "classmethod": any(expr(d) == "classmethod" for d in child.decorator_list)}
                    if child.name == "__init__":
                        types = {a.arg: expr(a.annotation) for a in child.args.args + child.args.kwonlyargs}
                        for assignment in ast.walk(child):
                            if isinstance(assignment, ast.Assign) and isinstance(assignment.value, ast.Name):
                                for target in assignment.targets:
                                    if isinstance(target, ast.Attribute) and expr(target.value) == "self":
                                        fields[target.attr] = {"type": types[assignment.value.id],
                                            "line": assignment.lineno, "inferred_from_constructor": True}
            bases = [expr(b) for b in node.bases]
            dec = [expr(d) for d in node.decorator_list]
            kind = "TypedDict" if "TypedDict" in bases else "Pydantic" if "Contract" in bases else (
                "frozen dataclass" if any("frozen=True" in d for d in dec) else
                "dataclass" if any(d.startswith("dataclass") for d in dec) else "class")
            info = {"file": rel, "line": node.lineno, "bases": bases, "kind": kind,
                    "fields": fields, "methods": methods}
            CLASSES[node.name] = info
            AUDIT["classes"][node.name] = info
    pipeline = MODULES["ai_power_social_news_platform/pipeline.py"]
    assert any(isinstance(n, ast.Assign) and expr(n.value) == "Orchestrator"
        and any(expr(t) == "Pipeline" for t in n.targets) for n in pipeline.body)


def wrap(s, width=78):
    return "\\n    ".join(textwrap.wrap(s, width=width, break_long_words=False,
        break_on_hyphens=False, replace_whitespace=False))


def decl(name, status=None, compact=False, methods=None):
    info = CLASSES[name]
    if not compact:
        SHOWN.add(name)
    stereotype = status or info["kind"]
    color = ("#FFF1DE" if status in {"stub", "partial"} else
        "#EAF4E7" if info["file"].endswith("/contracts.py") else
        "#F0EAF7" if info["file"].endswith("/schemas.py") else "#EAF3F8")
    label = name
    if name in {"NewsCollector", "EvidenceProvider", "TextSummarizer", "VideoSummarizer", "PostCreator"}:
        agent_names = {"NewsCollector":"Agent 01 - News Collector", "EvidenceProvider":"Agent 02 - Evidence Provider",
            "TextSummarizer":"Agent 03 - Text Summarizer", "VideoSummarizer":"Agent 04 - Video Summarizer",
            "PostCreator":"Agent 05 - Post Creator"}
        label += "\\n" + agent_names[name]
    lines = [f"' {info['file']}:{info['line']}", f'class "{label}" as {name} <<{stereotype}>> {color} {{']
    if not compact:
        for field, meta in info["fields"].items():
            default = " = " + meta["default"] if "default" in meta else ""
            lines.append("  {field} + " + wrap(field + " : " + meta["type"] + default))
        if name == "Contract":
            lines.append('  {static} {field} + model_config = ConfigDict(\\n    extra="forbid", hide_input_in_errors=True)')
        for method, meta in info["methods"].items():
            if methods is not None and method not in methods:
                continue
            prefix = "{static} " if meta["classmethod"] else ""
            suffix = " [raises NotImplementedError]" if meta["stub"] else ""
            if name == "Orchestrator" and method == "prepare_review":
                suffix = " [guard: Social Post Text required]"
            lines.append("  " + prefix + "{method} + " + wrap(meta["signature"] + suffix))
    lines.append("}")
    return "\n".join(lines)


def module(name, rel, names=None):
    lines = [f"' {rel}", f'class "{rel.removeprefix("ai_power_social_news_platform/")}" as {name} <<module>> #F1F1F5 {{']
    for node in MODULES[rel].body:
        if isinstance(node, ast.FunctionDef) and (names is None or node.name in names):
            sign = "-" if node.name.startswith("_") else "+"
            lines.append(f"  {{static}} {{method}} {sign} " + wrap(signature(node)))
    return "\n".join(lines + ["}"])


def relation(a, b, kind, label, evidence, cardinality=None):
    arrow = {"association": f"-[#13766F]->", "dependency": f".[#60758D].>",
             "inheritance": f"-[#9B789D]-|>"}[kind]
    AUDIT["relations"].append({"source": a, "target": b, "kind": kind,
        "label": label, "evidence": evidence, "multiplicity": cardinality})
    count = f' "{cardinality}"' if cardinality else ""
    return f"{a} {arrow}{count} {b}" + (f" : {label}" if label else "")


def assoc(a, field, b, cardinality="1"):
    assert re.search(r"\b" + b + r"\b", CLASSES[a]["fields"][field]["type"])
    info = CLASSES[a]
    return relation(a, b, "association", field,
        info["file"] + ":" + str(info["fields"][field]["line"]), cardinality)


def dep(a, b, label, evidence):
    return relation(a, b, "dependency", label, evidence)


def base(a, b="Contract"):
    assert b in CLASSES[a]["bases"]
    return relation(a, b, "inheritance", "", CLASSES[a]["file"] + ":" + str(CLASSES[a]["line"]))


def package(label, alias, lines, color="#F7FAFC"):
    # Semantic sections stay in the editable source; color groups in the canvas
    # allow short cross-module routes without imposing rigid package rectangles.
    return "' " + label + "\n" + "\n".join(lines)


def note(target, text):
    return f"note bottom of {target}\n" + text + "\nend note"


def generate():
    inspect_source()
    agents = ["NewsCollector", "EvidenceProvider", "TextSummarizer", "VideoSummarizer", "PostCreator"]
    parts = []
    parts.append(package("Entry points & configuration", "EntryPackage", [
        'class "main.py" as Entry <<module>> #F1F1F5',
        module("CLI", "ai_power_social_news_platform/__main__.py"), decl("Settings"),
        note("CLI", "Standalone CLI bypasses Orchestrator.\n--check-input loads input/context without a model call.\nNormal run creates the engine and saves its result."),
    ]))
    parts.append(package("Internal Orchestration Layer", "ControlPackage", [
        'class "pipeline.Pipeline" as Pipeline <<alias>> #F1F1F5',
        decl("Orchestrator", "implemented control"),
        module("Review", "ai_power_social_news_platform/review.py"),
        note("Pipeline", "Pipeline = Orchestrator: the same class object.\nNot a subclass or second workflow engine."),
        note("Orchestrator", "run_from_posts: evidence then text, each with a deep copy.\nThe branches do not consume each other's output.\nprepare_review joins text + evidence, then requests video.\nStops at ReviewPackage; publish is a separate call.\nHuman decision is external, never automatically approved.\nExceptions propagate. No async, persisted state or recovery."),
    ], "#F0F6FC"))
    parts.append(package("Agent 01 | news_collector", "CollectorPackage", [decl("NewsCollector", "stub"),
        note("NewsCollector", "Interface only. X search and Gemini exploration are future work.\nNo trend algorithm, scheduler, history store or API client.")], "#FFFAF0"))
    parts.append(package("Agent 02 | evidence_provider", "EvidencePackage", [decl("EvidenceProvider", "stub")], "#FFFAF0"))
    parts.append(package("Agent 04 | video_summarizer", "VideoPackage", [decl("VideoSummarizer", "stub"),
        note("VideoSummarizer", "No TTS, capture, composition or video API implementation.\nOutput contract references only the final video file.")], "#FFFAF0"))
    parts.append(package("Agent 05 | post_creator", "PostPackage", [decl("PostCreator", "partial"),
        note("PostCreator", "Approval check implemented; X publishing is a stub.\nNever fabricates a successful publication receipt.")], "#FFFAF0"))

    shared = [decl(n) for n, info in CLASSES.items() if info["file"].endswith("/contracts.py")]
    shared += ['class "Type aliases (contracts.py)" as Aliases <<aliases>> #F1F1F5 {\n'
        '  {field} JSONRecord = dict[str, Any]\n  {field} XTrendsJSON = JSONRecord | list[JSONRecord]\n}',
        note("HumanApproval", "External decision about one PublicationDraft.\nChecks approved=True, nonblank reviewer and equal draft.\nDoes not authenticate reviewer or verify video bytes."),
        note("TextSummaryResult", "Only voiceover_script is currently generated.\nnews_brief and social_post_text remain None.\nvoiceover_details preserves the complete engine result\nas JSON, including provenance; it is not a model reference."),
        note("VerifiedClaim", "evidence_ids and post_ids are string values.\nThey do not hold evidence/post objects.\nResearch and earliest-source identification are unimplemented."),
    ]
    parts.append(package("Shared inter-Agent contracts | contracts.py", "SharedPackage", shared, "#F3F8F2"))

    textparts = [decl("TextSummarizer", "partial"), decl("TextSummarizerAgent", "implemented"),
        module("Validation", "ai_power_social_news_platform/text_summarizer/agent.py"),
        note("TextSummarizerAgent", "Existing voiceover engine behind Agent 03, not a sixth Agent.\nChecks input/source-index consistency and generated references.\nChecks spoken_text spans and available visual references.\nThese checks do not verify news facts or audio duration.\nWord-count target is 85-95; no automatic rewrite."),
    ]
    parts.append(package("Agent 03 | text_summarizer | generation", "TextPackage", textparts, "#F1F8FA"))
    parts.append(package("Agent 03 | text_summarizer | input / output", "IOPackage", [
        module("InputLoader", "ai_power_social_news_platform/text_summarizer/input_loader.py"),
        module("Writer", "ai_power_social_news_platform/text_summarizer/output_writer.py"),
        note("Writer", "Creates a fresh output folder; refuses existing directories.\nSaves result.json and the four-section result.md."),
    ]))
    parts.append(package("Agent 03 | context_loader.py", "ContextPackage", [
        module("ContextLoader", "ai_power_social_news_platform/text_summarizer/context_loader.py"), decl("Context"),
        'artifact "prompts/system_prompt.md" as SystemPrompt #FFFBEF',
        'artifact "prompts/style_profile.md" as StyleProfile #FFFBEF',
        note("ContextLoader", "System: original System Prompt + TRANSPORT_INSTRUCTIONS.\nDeveloper: Style Profile. User: serialized NewsInput.\nHashes both documents and transport instructions.\nNo Few-shot Examples; no image/video bytes are supplied.\n120,000-character limit; reject rather than truncate."),
    ]))
    parts.append(package("Agent 03 | llm_client.py", "LLMPackage", [
        decl("OpenAILLMClient", "implemented"), decl("LLMReply"), decl("LLMError"),
        note("OpenAILLMClient", "Official SDK; responses.parse(text_format=GeneratedContent).\nstore=False, truncation=disabled; max_output_tokens=6000.\n120s timeout, up to 2 SDK retries; no tools or agent framework.\nRefusal, incomplete output and invalid schema raise LLMError.\nCredentials remain local; error messages are sanitized."),
    ]))
    schema = [decl(n) for n, info in CLASSES.items() if info["file"].endswith("/schemas.py")]
    schema += [module("SchemaHelpers", "ai_power_social_news_platform/text_summarizer/schemas.py"),
        'class "Schema type aliases" as SchemaTypes <<aliases>> #F1F1F5 {\n'
        '  {field} Text = Annotated[str, Field(min_length=1)]\n'
        '  {field} Identifier = Annotated[str, Field(\\n    pattern="^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]\n}',
        note("NewsInput", "Nonblank topic; ISO date or timezone-aware as_of.\nAt least one fact or post; IDs globally unique within input.\nAsset source_refs must reference input facts or posts.\nFact.source_urls requires at least one HTTP(S) URL."),
        note("GeneratedContent", "Strict structured output: four original content sections.\nclaim_source_map has at least one claim; visual_plan has 4-6 beats.\nClaimSource.source_refs requires at least one string.\nReferences are input IDs/URLs, not Python object associations."),
        note("Provenance", "Retains raw JSON, SHA-256 and source-index mappings.\nSourceRecord.raw_pointer locates original input records.\nInput file path/hash are populated by the file loader."),
        note("RunMetadata", "Records model, response ID, context hashes and word count.\nHuman review is required; speech duration is not verified."),
    ]
    parts.append(package("Agent 03 | schemas.py | validated data models", "SchemaPackage", schema, "#F6F2FA"))
    parts.append(package("External SDK, API & base types", "ExternalPackage", [
        'class "openai.OpenAI" as OpenAI <<external SDK>> #E8EDF3',
        'interface "OpenAI Responses API" as OpenAIAPI <<external service>> #E8EDF3',
        'class "pydantic.BaseModel" as BaseModel <<external>> #E8EDF3',
        'class "RuntimeError" as RuntimeError <<built-in>> #E8EDF3',
    ], "#F8F8FA"))

    # Persistent references and real inheritance are inferred from fields/bases.
    edges = []
    for name, info in CLASSES.items():
        for field, meta in info["fields"].items():
            for target in re.findall(r"\b[A-Za-z_]\w*\b", meta["type"]):
                if target not in CLASSES:
                    continue
                count = "0..*" if meta["type"].startswith(("list[", "dict[")) else "1"
                if (name, field) == ("GeneratedContent", "claim_source_map"):
                    count = "1..*"
                if (name, field) == ("GeneratedContent", "visual_plan"):
                    count = "4..6"
                edges.append(assoc(name, field, target, count))
        for parent in info["bases"]:
            if parent in CLASSES or parent in {"BaseModel", "RuntimeError"}:
                edges.append(base(name, parent))

    path = lambda name: CLASSES[name]["file"]
    calls = [
        ("Pipeline", "Orchestrator", "alias of", "ai_power_social_news_platform/pipeline.py"),
        ("Orchestrator", "Review", "publish: check approval", path("Orchestrator")),
        ("PostCreator", "Review", "run: check approval", path("PostCreator")),
        ("TextSummarizer", "InputLoader", "prepare_news", path("TextSummarizer")),
        ("TextSummarizerAgent", "InputLoader", "prepare_news", path("TextSummarizerAgent")),
        ("TextSummarizerAgent", "ContextLoader", "build_context", path("TextSummarizerAgent")),
        ("TextSummarizerAgent", "Validation", "validate_content", path("TextSummarizerAgent")),
        ("TextSummarizerAgent", "GeneratedContent", "validate reply", path("TextSummarizerAgent")),
        ("TextSummarizerAgent", "RunMetadata", "create", path("TextSummarizerAgent")),
        ("Orchestrator", "PublicationDraft", "create", path("Orchestrator")),
        ("InputLoader", "SourceRecord", "create source index", "ai_power_social_news_platform/text_summarizer/input_loader.py"),
        ("InputLoader", "Provenance", "create", "ai_power_social_news_platform/text_summarizer/input_loader.py"),
        ("OpenAILLMClient", "OpenAI", "create / responses.parse", path("OpenAILLMClient")),
        ("OpenAI", "OpenAIAPI", "HTTPS /v1/responses", path("OpenAILLMClient")),
        ("OpenAILLMClient", "GeneratedContent", "text_format", path("OpenAILLMClient")),
        ("OpenAILLMClient", "LLMError", "raise", path("OpenAILLMClient")),
        ("Entry", "CLI", "main", "main.py"),
        ("CLI", "InputLoader", "load_news_input", "ai_power_social_news_platform/__main__.py"),
        ("CLI", "ContextLoader", "--check-input", "ai_power_social_news_platform/__main__.py"),
        ("CLI", "TextSummarizerAgent", "create / run", "ai_power_social_news_platform/__main__.py"),
        ("CLI", "OpenAILLMClient", "create", "ai_power_social_news_platform/__main__.py"),
        ("CLI", "Settings", "from_env", "ai_power_social_news_platform/__main__.py"),
        ("CLI", "Writer", "save_result", "ai_power_social_news_platform/__main__.py"),
        ("CLI", "LLMError", "catch", "ai_power_social_news_platform/__main__.py"),
        ("ContextLoader", "SystemPrompt", "read UTF-8", "ai_power_social_news_platform/text_summarizer/context_loader.py"),
        ("ContextLoader", "StyleProfile", "read UTF-8", "ai_power_social_news_platform/text_summarizer/context_loader.py"),
        ("Fact", "SchemaHelpers", "check_url", path("Fact")),
        ("Post", "SchemaHelpers", "check_url", path("Post")),
        ("VisualAsset", "SchemaHelpers", "check_url", path("VisualAsset")),
    ]
    edges += [dep(*entry) for entry in calls]

    # Combine all parameter/return-type uses between the same two nodes into one edge.
    # Existing associations already express constructor/field dependencies.
    already = {(r["source"], r["target"]) for r in AUDIT["relations"]}
    alias_targets = {"JSONRecord": "Aliases", "XTrendsJSON": "Aliases", "Text": "SchemaTypes", "Identifier": "SchemaTypes"}
    usages = {}
    def record_types(source, annotation, role, location):
        if annotation is None:
            return
        for token in set(re.findall(r"\b[A-Za-z_]\w*\b", annotation)):
            target = token if token in CLASSES else alias_targets.get(token)
            if not target or source == target or (source, target) in already:
                continue
            item = usages.setdefault((source,target), {"roles":set(), "locations":set()})
            item["roles"].add(role)
            item["locations"].add(location)

    for name, info in CLASSES.items():
        for f, meta in info["fields"].items():
            record_types(name, meta["type"], "type", info["file"]+":"+str(meta["line"]))
        for n in MODULES[info["file"]].body:
            if isinstance(n, ast.ClassDef) and n.name == name:
                for method in n.body:
                    if not isinstance(method, ast.FunctionDef):
                        continue
                    loc = info["file"]+":"+str(method.lineno)
                    for arg in method.args.args + method.args.kwonlyargs:
                        record_types(name, expr(arg.annotation), "in", loc)
                    record_types(name, expr(method.returns), "out", loc)
    modules = {"Review":"review.py", "CLI":"__main__.py", "Validation":"text_summarizer/agent.py",
        "InputLoader":"text_summarizer/input_loader.py", "Writer":"text_summarizer/output_writer.py",
        "ContextLoader":"text_summarizer/context_loader.py", "SchemaHelpers":"text_summarizer/schemas.py"}
    for name, rel in modules.items():
        rel = "ai_power_social_news_platform/"+rel
        for method in MODULES[rel].body:
            if not isinstance(method, ast.FunctionDef):
                continue
            for arg in method.args.args + method.args.kwonlyargs:
                record_types(name, expr(arg.annotation), "in", rel+":"+str(method.lineno))
            record_types(name, expr(method.returns), "out", rel+":"+str(method.lineno))
    for (a,b), use in sorted(usages.items()):
        edges.append(dep(a,b," / ".join(sorted(use["roles"])), "; ".join(sorted(use["locations"]))))

    assert SHOWN == set(CLASSES), f"Unshown classes: {set(CLASSES)-SHOWN}"
    header = [
        "' Single connected UML model: each declared production class appears once.",
        "@startuml unified_system", "allowmixing",
        "top to bottom direction", "skinparam backgroundColor white",
        "skinparam defaultFontName Arial", "skinparam defaultFontSize 16",
        "skinparam titleFontSize 28", "skinparam titleFontStyle bold",
        "skinparam classAttributeFontSize 16", "skinparam classFontStyle bold",
        "skinparam classAttributeIconSize 0", "skinparam shadowing false",
        "skinparam roundcorner 0", "skinparam packageStyle rectangle",
        "skinparam linetype ortho",
        "skinparam nodesep 70", "skinparam ranksep 95",
        "skinparam ArrowFontSize 12", "skinparam ArrowThickness 1.2",
        "skinparam classBorderColor #52677A", "skinparam packageBorderColor #8A9CAA",
        "skinparam NoteBackgroundColor #FFFBEF", "skinparam NoteBorderColor #B8AD89",
        "hide circle", "hide empty members",
        "title AI Power Social News Platform\\nUnified UML Class Diagram | Preliminary Implementation | INFO 5100 Assignment 5",
    ]
    legend = ["legend bottom left",
        "READING GUIDE - one connected system, one node per class",
        "Teal solid arrow = stored association; blue dashed arrow = call/type dependency; purple hollow triangle = inheritance.",
        "in / out = parameter / return-type dependency; it is NOT a runtime data-flow arrow. Multiplicity labels belong to association targets.",
        "Orange stub = not implemented; orange partial = implemented subset. Blue implemented = available code, not proof of full workflow completion.",
        "Control code is implemented; collection, research, video and publishing are stubs. News Brief and Social Post Text are unimplemented.",
        "Green = shared contracts; lavender = Pydantic models; blue = implementation; gray = modules / aliases / external types. TypedDict describes JSON dictionaries.",
        "Dataclasses carry data, not Pydantic validation. NotRequired is an optional key. Frozen is not deep immutability. Contract forbids extra fields.",
        "No composition/aggregation is asserted: references and constructor injection do not establish exclusive ownership or coupled object lifetimes.",
        "self/cls omitted; * preserves keyword-only arguments. Class-scoped operations are underlined. Missing return annotations stay absent.",
        "All explicit methods/fields retained; inherited/generated methods and routine standard-library helpers are not expanded. Source strings are not object links.",
        "X/Gemini/video API clients do not exist in current code; only the actual OpenAI integration is connected. Credentials are not included.",
        "endlegend", "@enduml", ""]
    grouped = [parts[0],
        package("System collaboration | control, Agent interfaces and shared contracts", "SystemGroup", parts[1:7], "#FCFDFE"),
        package("Text Summarizer | implemented generation path and models", "TextGroup", parts[7:12], "#FCFDFE"),
        parts[12]]
    alignment = ["' Layout only: align the standalone and orchestration entry points.",
        "Entry -[hidden]right-> Pipeline", "CLI -[hidden]right-> Orchestrator"]
    output = "\n".join(header + grouped + edges + alignment + legend)
    ids = re.findall(r'^(?:class|interface|artifact) ".*?" as (\w+)', output, re.M)
    assert len(ids) == len(set(ids)), "Duplicate nodes"
    assert len(re.findall(r"^@startuml",output,re.M)) == 1
    # Undirected connectivity ensures there are no isolated classes, models or module islands.
    graph = {n:set() for n in ids}
    for r in AUDIT["relations"]:
        graph[r["source"]].add(r["target"])
        graph[r["target"]].add(r["source"])
    seen, queue = set(), ["Orchestrator"]
    while queue:
        n = queue.pop()
        if n not in seen:
            seen.add(n)
            queue.extend(graph[n]-seen)
    assert seen == set(ids), f"Disconnected nodes: {set(ids)-seen}"
    AUDIT.update(class_count=len(CLASSES), node_count=len(ids), connected_components=1,
        view_count=1, pipeline_alias="Pipeline = Orchestrator")
    (OUT/"ai_power_social_news_platform.puml").write_text(output,encoding="utf-8")
    (OUT/"source_inventory.json").write_text(json.dumps(AUDIT,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")


def render(jar, deps=None):
    import sys
    import shutil
    if deps:
        sys.path.insert(0,str(Path(deps).resolve()))
    from svglib.svglib import svg2rlg
    from reportlab.graphics import renderPDF
    from reportlab.pdfgen.canvas import Canvas
    from pypdf import PdfReader
    scratch = OUT/".render"
    scratch.mkdir(exist_ok=True)
    command = ["java", "-Xmx2g", "-DPLANTUML_LIMIT_SIZE=40000", "-jar", str(Path(jar).resolve()),
        "-charset", "UTF-8", "-tsvg", "-o", str(scratch), str(OUT/"ai_power_social_news_platform.puml")]
    run = subprocess.run(command,capture_output=True,text=True)
    if run.returncode:
        raise RuntimeError(run.stderr)
    svg = scratch/"unified_system.svg"
    drawing = svg2rlg(str(svg))
    assert drawing is not None
    # Natural vector canvas: no paper-size scaling, no pagination, no raster embedding.
    width, height = drawing.width+64, drawing.height+80
    pdf = OUT/"ai_power_social_news_platform.pdf"
    canvas = Canvas(str(pdf),pagesize=(width,height),pageCompression=1)
    canvas.setTitle("AI Power Social News Platform - Unified UML Class Diagram")
    canvas.setAuthor("AI Power Social News Platform")
    renderPDF.draw(drawing,canvas,32,48)
    canvas.setFont("Helvetica",11)
    canvas.drawString(32,20,"INFO 5100 Assignment 5 | One unified model | Zoom to inspect full class signatures and cross-module relationships")
    canvas.drawRightString(width-32,20,"1 / 1")
    canvas.save()
    reader = PdfReader(pdf)
    assert len(reader.pages) == 1
    text = reader.pages[0].extract_text()
    for name, info in CLASSES.items():
        assert name in text, f"Missing PDF class {name}"
        for field in info["fields"]:
            assert field in text, f"Missing field {name}.{field}"
        for method in info["methods"]:
            assert method in text, f"Missing operation {name}.{method}"
    images = [obj for obj in reader.pages[0].get("/Resources",{}).get("/XObject",{}).values()
        if obj.get_object().get("/Subtype") == "/Image"]
    assert not images, "Expected vector PDF"
    for path,digest in AUDIT["files"].items():
        assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest() == digest
    from xml.etree import ElementTree as ET
    ns = {"s":"http://www.w3.org/2000/svg"}
    entities, boxes = {}, {}
    for group in ET.parse(svg).findall('.//s:g[@class="entity"]',ns):
        name = group.get("data-qualified-name")
        if not name or name.startswith("GMN"):
            continue
        assert name not in entities, f"Duplicate rendered node: {name}"
        entities[name] = group
        rect = group.find("s:rect",ns)
        if rect is not None:
            boxes[name] = tuple(float(rect.get(k)) for k in ["x","y","width","height"])
        if name in CLASSES:
            node_text = " ".join("".join(t.itertext()) for t in group.findall(".//s:text",ns))
            for member in [*CLASSES[name]["fields"], *CLASSES[name]["methods"]]:
                assert member in node_text, f"Missing node member: {name}.{member}"
    assert len(entities) == AUDIT["node_count"]
    for a,(x,y,w,h) in boxes.items():
        for b,(xx,yy,ww,hh) in boxes.items():
            if a < b:
                assert not (min(x+w,xx+ww)>max(x,xx)+.1 and min(y+h,yy+hh)>max(y,yy)+.1), (a,b)
    shutil.copyfile(svg,OUT/"ai_power_social_news_platform.svg")
    report = {"page_count":1, "page_points":[round(width,1),round(height,1)],
        "class_count":len(CLASSES), "unique_nodes":AUDIT["node_count"],
        "semantic_relations":len(AUDIT["relations"]), "connected_components":1,
        "duplicate_nodes":0, "raster_image_objects":0, "all_class_members_present":True,
        "rendered_unique_nodes":len(entities), "node_rectangle_overlaps":0,
        "all_members_checked_in_own_svg_node":True,
        "production_sources_unchanged_during_build":True}
    (OUT/"validation.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report,indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plantuml-jar",type=Path)
    parser.add_argument("--doc-deps",type=Path)
    args = parser.parse_args()
    generate()
    if args.plantuml_jar:
        render(args.plantuml_jar,args.doc_deps)
