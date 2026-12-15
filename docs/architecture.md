# Architecture

Brain is a public open-source, strictly local academic semantic search engine for Linux. The target is Arch Linux with Omarchy, Hyprland and Walker on a Ryzen 7 8840HS with Radeon 780M graphics and 16 GB RAM. English and Azerbaijani are first-class retrieval languages.

## Locked decisions

- Retain and stabilize the existing Python implementation and uv workflow.
- SQLite is the authoritative store. Use FTS5 for lexical retrieval, sqlite-vec for semantic retrieval, and weighted reciprocal rank fusion to combine ranked results.
- Use BGE-M3 via local Ollama as the initial embedding baseline. Benchmark embedding models, runtimes, chunk sizes, and ranking parameters before changing defaults.
- Keep the CLI and Textual TUI. Linux desktop integrations are optional.
- Brain operates strictly locally. Indexed text, queries, embeddings and generation context stay on the host. Reject remote or unverifiable inference routes before sending payloads. The restriction applies to both embedding and generation. Engineering agents use repository material and synthetic fixtures.
- Search works independently of generative models. Lexical results remain available during embedding outages. CPU operation is supported and GPU acceleration is optional.

## Stabilization invariants

- Attribute search results to verifiable source locations. Show a range or uncertainty when finer attribution cannot be established.
- Treat incomplete or inaccessible scans as insufficient evidence for deleting indexed records. Bind Walker selection to the results displayed in that invocation.
- Make lexical indexing independent of semantic enrichment. Resume enrichment safely and compare embedding fingerprints before reusing vectors. Bound memory use and distinguish processing errors from empty results.
- Validate behavior with synthetic English and Azerbaijani fixtures and isolated databases.

## Local inference trust boundary

Brain uses a direct HTTP loopback listener operated by the owner as a trusted Ollama daemon. The shared client pins `localhost` to an IPv4 loopback literal, accepts validated loopback literals, and disables environment proxies and redirects. Before sending embedding or generation inputs, the client verifies the live cloud-disable policy and checks that the requested model resolves to an installed local artifact with the required capability. The daemon and operating system form the trust boundary. Loopback HTTP does not authenticate arbitrary local software that impersonates the daemon, and forwarding listeners are unsupported.

The CLI, TUI, watcher, and doctor share this policy. Doctor sends metadata only. Existing lexical results remain available during inference failures. Indexing still requires a verified embedder. See the [README](../README.md), [roadmap](roadmap.md), and [engineering log](engineering-log.md).
