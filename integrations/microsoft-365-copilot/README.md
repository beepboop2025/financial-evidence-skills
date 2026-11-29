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
`scripts/build_m365_agents.py`. Every agent pins its tools, so the functions Copilot indexes ship
inside the package and a reviewer sees exactly what the agent can call. A changed tool needs a new
store review.

## Live test, 29 November 2026

Run in the LiquiLens tenant as a Copilot Chat (Basic) user with no Copilot licence, after uploading
each package through the Microsoft 365 admin center (Agents, All agents, Add agent).

- **LiquiLens works, but not on every prompt.** Two minutes after upload it answered register and
  bank questions from its tools, with citations and the verified publisher name. Later the same
  starter sometimes got no tools: of nine LiquiLens prompts during the afternoon's heavy testing,
  four answered from tools. Microsoft's developer-mode page says an empty match after earlier successes
  can mean throttling. Do not submit an agent to the store until it answers reliably.
- **Seiche and Palimpsest got no tools, and neither did four diagnostic builds.** Copilot's developer
  mode shows why. Type `-developer on` in the agent's chat, ask a starter, then open Agent debug info
  and Raw info. For LiquiLens the `enabledPlugins` entry carries the plugin's `name` and `iconUrl`.
  For every other agent it carries only the id, version and `"source": "MOS3"`, and
  `matchedFunctionCandidates` is always empty. The plugin is enabled but never entered Copilot's
  runtime app index, so the model sees no function and no server is called.
- **What it is not.** A diagnostic build with LiquiLens's byte-identical tools, instructions and icon
  under a new app id and name was not indexed either, so it is not the tool text, pinning or the
  icon. Hosts on liquilens.in and on seiche.info failed alike, so it is not the domain. The servers
  answer a Copilot-shaped request (user agent `Microsoft-Copilot/1.0`, no Origin header) correctly,
  and the Seiche edge log recorded no request from Copilot during a failing prompt. Service health
  showed Copilot Chat healthy.
- **What decides indexing: how the agent reached the user.** The two agents that were indexed,
  LiquiLens and a later Seiche copy, reached the user only through the admin's pre-install. Every
  agent that stayed unindexed had been added by the user with Add in Copilot before the pre-install
  arrived. The Seiche copy's pre-install took about 40 minutes to land, and its plugin entry then
  carried `name` and `iconUrl`. Both indexed agents had also been tried through Teams' "Upload an app
  to your org's app catalog" first (refused by the tenant's custom-app policy), so that step may
  matter too. Until this is settled: publish from the admin center with pre-install, wait for the
  agent to appear, and do not click Add.
- **`outputSchema` stops function matching (confirmed 30 November 2026).** The indexed Seiche copy
  matched no function while its pinned tool definitions carried `outputSchema` blocks. The same
  copy rebuilt without them (package 1.0.1) matched all eight functions and called two for a
  money-market question (conversation b2db8d0a, request b6ce3a9a). The build now drops
  `outputSchema` from every shipped tool definition and the tests fail if one returns; Seiche
  (1.0.5) and NarcoScope (1.0.2) are the packages that changed.
- **What to do next.** Deliver Seiche 1.0.5 through the admin center with pre-install, wait for it
  to appear, then re-run the developer-mode check. If an indexed agent still matches nothing,
  report it through Copilot's feedback box with the `#extensibility` tag, or to the store
  concierge, quoting the conversation and request ids kept in the evidence folder.
- **Even an indexed agent needs prompts that match a function.** In one LiquiLens chat, "Summarize
  the latest RBI supervisory actions with dates and sources" matched no function. Microsoft's
  guidance is to write function descriptions as "Use this function when ..." and to keep them under
  1,024 characters.

## What the tests already enforce

Microsoft "Guidelines to validate agents" (Must fix), checked on every build: identical names across
the three manifests; at least three conversation starters; no URLs, emojis, hidden characters or
instructional phrases in descriptions, instructions or starters; a prompt for every exposed tool;
icon sizes; field length limits; HTTPS endpoints. The lab's own rules ride along: no en or em dashes,
no forecast, affiliation or superlative claims, research-only scope, every agent grounded with
`discourage_model_knowledge`. All twelve JSON files also pass Microsoft's published JSON schemas
(app manifest 1.30, declarative agent v1.9, plugin v2.4), checked 29 November 2026.

## What still needs a live check

- **Origin header (settled for Copilot Chat).** The LiquiLens, Palimpsest and NarcoScope servers
  answer `initialize` with HTTP 403 when a request carries an `Origin` header of
  `https://copilotstudio.microsoft.com` or `https://m365.cloud.microsoft`. The LiquiLens agent still
  reached its server in the live test, so Copilot Chat's server-side calls do not send one. Copilot
  Studio connectors may; check before using that route.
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
  confirm with the store's concierge if a reviewer asks. In the live test the host's domain made no
  difference.
- **Anonymous access.** Microsoft supports `None` for MCP actions, and its guide suggests adding
  authentication before production. These servers are public research by design; say so in the test
  notes if a reviewer asks.

## Try one in your own tenant

Microsoft 365 admin center: Agents, All agents, Add agent, then upload
`<id>-microsoft-365-agent.zip`, publish it to specific users and, optionally, pre-install it for
them. This route works even when the tenant blocks custom app upload in Teams. To replace an agent
already in the tenant, open it and use Update in store; the package version must be higher than the
one installed. Teams also takes the zip (Apps, Manage your apps, Upload an app, Upload a custom app)
when the tenant allows custom app upload. The agent then appears in Copilot Chat's agent list. Run
the developer-mode check above before relying on it.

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
