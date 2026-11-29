# Microsoft 365 Copilot agents

Four declarative agents that put the lab's public research into Microsoft 365 Copilot: in Copilot
Chat, Teams, Outlook, Word, Excel and PowerPoint. Each agent is one Microsoft 365 app package whose
only action is the product's public, read-only MCP server.

| Agent | MCP server | Tools | Store wave |
| --- | --- | --- | --- |
| LiquiLens | `https://api.liquilens.in/mcp` | 10 pinned (India lender research) of 28 | 1 |
| Seiche | `https://api.seiche.info/mcp` | all 8, pinned | 1 |
| Palimpsest | `https://api.seiche.info/palimpsest/mcp` | all 7, pinned | 1 |
| NarcoScope | `https://www.narcoscope.com/mcp` | 10 pinned of 14 (core evidence reads) | 2 |

LiquiLens Undertow is held: most of its tools are crypto market research, which the Microsoft store
asks to clear a per-market legal compliance review, and its site mark is the LiquiLens mark. Riptide
is never distributed.

## Who can use them

Microsoft's licensing table (Microsoft Learn, "Set up your development environment", read 29 November
2026) lists declarative agents with custom actions as available in Copilot Chat without usage
billing, and agents grounded in instructions and public data as included with Copilot Chat. These
agents use only instructions and an anonymous public MCP action, so a Microsoft 365 user does not need
a Microsoft 365 Copilot license to use them once an admin allows the agent. They read no tenant data.

## Files

- `agents.json`: the only file to edit. Names, copy, rules, starters and one test prompt per tool.
- `<id>/appPackage/`: generated `manifest.json` (app manifest 1.30), `declarativeAgent.json`
  (schema v1.9), `ai-plugin.json` (plugin schema v2.4, `RemoteMCPServer`, auth `None`) and, for a
  pinned tool set, `mcp-tools.json`. `color.png` (192 x 192) and `outline.png` (32 x 32, white on
  transparent) come from each product site's own mark.
- `<id>/<id>-microsoft-365-agent.zip`: the package to upload. Deterministic; `SHA256SUMS` lists each.
- `<id>/TEST-NOTES.md`: reviewer notes with every starter, one prompt per exposed tool and the
  out-of-scope prompts. Paste it into the Partner Center test notes.
- `<id>/tools-snapshot.json`: the server's `tools/list` at capture time.

```bash
python3 scripts/build_m365_agents.py                  # regenerate after editing agents.json
python3 scripts/build_m365_agents.py --refresh-tools  # re-read each server's tools/list first
python3 scripts/build_m365_agents.py --check          # what CI runs
python3 -m unittest tests.test_m365_agents
```

Which tools an agent exposes is decided in one place, `store_tool_policy()` in
`scripts/build_m365_agents.py`. Every agent pins its tools: in the 29 November 2026 live test in
Microsoft 365 Copilot (Basic) the pinned LiquiLens agent answered from its tools while a Seiche build
that relied on dynamic discovery received none. Pinned tools ship inside the package and need a new
store review when they change.

## What the tests already enforce

Microsoft "Guidelines to validate agents" (Must fix), checked on every build: identical names across
the three manifests; at least three conversation starters; no URLs, emojis, hidden characters or
instructional phrases in descriptions, instructions or starters; a prompt for every exposed tool;
icon sizes; field length limits; HTTPS endpoints. The lab's own rules ride along: no en or em dashes,
no forecast, affiliation or superlative claims, research-only scope, every agent grounded with
`discourage_model_knowledge`. All twelve JSON files also pass Microsoft's published JSON schemas
(app manifest 1.30, declarative agent v1.9, plugin v2.4), checked 29 November 2026.

## What still needs a live check

- **Origin header (check this first).** On 29 November 2026 the LiquiLens, Palimpsest and NarcoScope
  servers answered `initialize` with HTTP 403 when the request carried an `Origin` header of
  `https://copilotstudio.microsoft.com` or `https://m365.cloud.microsoft`; Seiche answered 200. If
  Copilot's server calls carry an Origin header, those three agents cannot reach their tools until
  the servers allow Microsoft's origins. Sideload the LiquiLens agent and run one starter to find out.
- **Shared egress and per-address limits.** Copilot reaches the servers from Microsoft's shared
  egress addresses, so per-address anonymous limits pool every user of an agent: Seiche allows 200
  calls a UTC day per address, and LiquiLens 60 a minute on `/mcp`. One busy tenant could exhaust
  them for everyone, and the store's 99.9% reliability bar counts a throttled answer as a failure.
  Decide how platform traffic is budgeted before submitting.
- **Response time.** The store asks for 2 s at the median, 5 s at the 75th percentile and 9 s at the
  99th. Measured from India on 29 November 2026: LiquiLens tools 0.2 to 1.6 s, Palimpsest 0.7 to
  2.2 s, NarcoScope 0.2 s, Seiche's broad reads about 3 s with 44 to 54 KB answers. Copilot truncates
  large plugin output, so each agent's instructions ask for summary views first.
- **Citations, graceful errors and client coverage.** Try every starter in Teams (desktop and web),
  in Copilot Chat on the web and in Word before submitting.
- **Endpoint domains.** The store requires server calls from a domain verified for the developer.
  liquilens.in, seiche.info and narcoscope.com are verified domains of the LiquiLens Entra tenant;
  confirm with the store's concierge if a reviewer asks.
- **Anonymous access.** Microsoft supports `None` for MCP actions, and its guide suggests adding
  authentication before production. These servers are public research by design; say so in the test
  notes if a reviewer asks.

## Try one in your own tenant

Teams: Apps, then Manage your apps, then Upload an app, then Upload a custom app, and choose
`<id>-microsoft-365-agent.zip`. The tenant must allow custom app upload. The agent then appears in
Copilot Chat's agent list and in Teams.

## Submit to the Microsoft 365 store

1. Validate the zip in Teams Developer Portal (Apps, Import app, then Publish, Validate), or run
   `wiqd plugin validate --mode package --package-file <zip>` from Microsoft's Work IQ Dev Tools. Both
   upload a temporary copy and need a Microsoft 365 sign-in.
2. Partner Center, Marketplace offers, New offer, **Apps and agents for Microsoft 365 and Copilot**
   (the Microsoft 365 and Copilot program is already active for publisher LiquiLens).
3. Upload the zip. Use `name.full`, `description.short` and `description.full` from the generated
   `manifest.json` for the listing, the policy and support links below, and `TEST-NOTES.md` for the
   test notes. Add at least one screenshot per agent from a real Teams or Copilot Chat session.
4. Microsoft returns a validation report, usually within a few working days; its concierge writes
   from teamsubm@microsoft.com.

Privacy: https://liquilens.in/privacy/ · Terms: https://liquilens.in/terms/ · Support:
https://liquilens.in/support/ · Publisher: LIQUILENS PRIVATE LIMITED. Marketing copy may say
"available in the Microsoft 365 Agent Store" only after a listing is live, and never "certified by"
or "partner of" Microsoft.
