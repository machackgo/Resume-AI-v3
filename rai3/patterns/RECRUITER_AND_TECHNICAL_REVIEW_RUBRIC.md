# Recruiter and Technical Review Rubric (single combined pass)

Run ONE review pass that adopts three perspectives in order. Rate each criterion strong / adequate / weak, quote the offending line for every weak rating, and give one concrete fix.

## Hard prohibitions for the reviewer
- Do NOT output an ATS score, ATS pass/fail, keyword-match percentage, "interview probability", "hire likelihood", or any numeric prediction of hiring outcomes. No source supports such numbers; there is no public ATS scoring standard, and inspected evidence says auto-rejection for formatting is rare.
- Do NOT add, strengthen or infer any claim, metric, tool, title or date that is not in the evidence KB. Flag unsupported claims; never "fix" them by inventing.
- Say "reads as" or "likely to be scanned as", never "will be rejected/accepted".

## Perspective 1: Technical recruiter, 30-second scan
| Criterion | Strong | Adequate | Weak (what it looks like) |
|---|---|---|---|
| Role fit visible in top third | Degree/year, target-role evidence and core stack readable without inference | Fit inferable after reading 2-3 lines | Top third is generic or filled with coursework/objective; role unclear |
| Section order and labels | Education then relevance-ordered evidence; non-employment work labelled Research/Projects | Order acceptable, one label slightly off | Personal/academic work under "Experience" or with employer-style title; skills first with no evidence |
| One page, single column, density | Fits one page at >=10pt, clear white space, aligned dates | Slightly tight or one uneven spacing | Two pages, tiny type, tables/icons/columns, ragged dates |
| Scannable bullets | 1 line preferred, <=2; verb-first; one idea each | A few 3-line bullets | Paragraph bullets, repeated opening verbs, "responsible for" |
| Seniority/stage honesty | Reads as an MS student/new grad with credible scope | Minor scope blur | Inflated titles, "led" without evidence, implies employment/clients/production |
| Contact and links | Name, email, phone, city, GitHub/LinkedIn present, links usable | One missing | Photo/personal data, dead or irrelevant links |

## Perspective 2: Technical hiring manager, depth
| Criterion | Strong | Adequate | Weak |
|---|---|---|---|
| Specific engineering contribution | Each bullet states what the candidate built/decided and why | Most bullets specific | Task lists, team claims, "worked on X" |
| Mechanism explained concisely | Technique + one design decision, understandable by an engineer in one clause | Technique named only | Either buzzwords with no mechanism or tutorial-length explanation |
| Results with conditions | Metric + baseline + dataset/workload/hardware, or an honest qualitative outcome | Metric with partial context | Bare numbers, metric without baseline, "improved efficiency" |
| Project selection and depth | 2-4 substantial projects matched to role template; one defensible detail each | Relevant but thin | Many thin/tutorial/class projects; irrelevant projects filling space |
| Role-template alignment | Capabilities and metrics match the role policy (e.g. eval rigor for LLM, deployment for MLOps) | Partly aligned | Wrong emphasis (model accuracy for an infra role, tool lists for SRE) |
| Interview defensibility | Every line could be explained in 2 minutes by the candidate | A few lines risky | Claims that would collapse under one follow-up question |

## Perspective 3: Factual / ATS-text reviewer
| Criterion | Strong | Adequate | Weak |
|---|---|---|---|
| Evidence traceability | Every claim maps to an evidence-KB item | Minor paraphrase drift | Any number/tool/outcome without KB support, or numbers altered |
| Number integrity | Numbers match source incl. units, dataset, conditions | Rounded consistently | Changed, merged or invented figures |
| Skills backed by evidence | Each Skills item appears in a bullet/project | A couple unbacked | Tool list with no usage; proficiency bars/ratings |
| Terminology and keywords | Posting terms used naturally once; acronyms spelled once | Slightly sparse or repeated | Keyword stuffing, posting copied, tools claimed but unused |
| Text extraction safety | Single column, standard headings, no header/footer content, plain-text paste reads in order | Minor glyph issues | Tables/columns/icons/special symbols scramble order |
| Language hygiene | No clichés, no defensive disclaimers, consistent tense/punctuation/dates | A few stock phrases | AI-sounding filler ("leveraged cutting-edge", "passionate"), apologetic hedges, typos |

## Output format
1. One verdict per perspective: ready / revise / not ready (qualitative only).
2. Table of weak items: quoted line, perspective, why, concrete fix limited to KB facts.
3. List of unsupported claims to remove.
4. No scores, percentages, or probabilities.

Basis: criteria derive from the pattern library (see PROFESSIONAL_RESUME_PATTERN_LIBRARY.json ids H*, F*, B*, T*, A*); the rubric itself is untested against hiring outcomes.
