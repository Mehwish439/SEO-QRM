"""Shared SEO intelligence layer: page understanding, project context, reasoning and a recommendation quality gate.

Used by every module that produces recommendations or AI output, so the reasoning is the same everywhere:

    pages     what a URL is (homepage, service, archive, default CMS content ...) and what kind of action suits it
    context   the project's business facts, search data, keyword mapping and recommendation history (one project only)
    reasoning turns one finding into a specific, evidence-backed analysis (what, where, evidence, cause, action, alternatives ...)
    quality   deterministic checks of a recommendation or an AI answer (evidence, relevance, specificity, accuracy ...)

Everything is derived on read from stored data: stored recommendations and history are never rewritten here.
"""
