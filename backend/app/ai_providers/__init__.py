"""Multi-provider AI layer: OpenAI, Groq, Google Gemini, Ollama and generic OpenAI-compatible endpoints.

* ``errors``     typed errors (authentication, rate limit, token limit, unavailable) with key redaction
* ``crypto``     encryption of API keys at rest
* ``providers``  provider catalogue and the HTTP calls (chat completion, model listing, connection test)
* ``manager``    per-user credentials, per-task routing and provider resolution
"""
