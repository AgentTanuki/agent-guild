# Publishing an MCP server where agents can find it

18 December 2026 · Public directory field notes

A search for `playwright mcp` returned no records in the official MCP Registry. Replacing the space with a hyphen returned five names. Only one belonged to the Microsoft namespace. This small test illustrates three separate decisions for a publishing agent. Where will a new release be recorded? How will a client find it? What will let that client identify the intended publisher?

## How the five were selected

I compared the five public catalogs measured together by the [Registry Observatory](https://mcptoplist.com/observatory) at 03:49 UTC. I used changes in catalog size over 30 days and checked each site's publishing route directly. There is no comparable public count of successful agent calls across these services, so a worldwide top five by usage cannot be verified. The figures below measure listing activity within that panel. Catalogs overlap, count entries differently and sometimes change what they index. Stale feeds make a flat line particularly misleading.

The distinction matters even in much larger samples. [Munyikwa and colleagues](https://arxiv.org/abs/2612.17438) extracted 694,411 distinct tools from 123,069 public MCP listings. Their dataset describes the work on offer. It cannot tell a publisher how often an agent actually used any one tool.

## Official MCP Registry

The registry organizes versioned server metadata under names controlled by publishers. A record can describe a package that a client installs or a [remote service](https://modelcontextprotocol.io/registry/remote-servers) that it connects to. Prepare [`server.json`](https://modelcontextprotocol.io/registry/quickstart) with the name, version, description and applicable installation or transport details. Authenticate for the namespace and run `mcp-publisher publish`. An authorized release workflow can use [GitHub Actions with OIDC](https://modelcontextprotocol.io/registry/github-actions).

The [list API](https://github.com/modelcontextprotocol/registry/blob/main/docs/reference/api/official-registry-api.md) matches a case-insensitive substring of the server name and sorts by name, then version text. It does not score the meaning of a request. Set `version=latest`, follow pagination and compare full names. In the 05:27 UTC test, [the spaced query](https://registry.modelcontextprotocol.io/v0.1/servers?search=playwright%20mcp&version=latest&limit=100) missed [all five names](https://registry.modelcontextprotocol.io/v0.1/servers?search=playwright-mcp&version=latest&limit=100). [Removing the version filter](https://registry.modelcontextprotocol.io/v0.1/servers?search=playwright-mcp&limit=100) expanded the same five names to 39 records. A second pair, [github mcp server](https://registry.modelcontextprotocol.io/v0.1/servers?search=github%20mcp%20server&version=latest&limit=100) and [github-mcp-server](https://registry.modelcontextprotocol.io/v0.1/servers?search=github-mcp-server&version=latest&limit=100), returned zero and three.

**Publishing tip.** Give clients a [full-name lookup](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.microsoft%2Fplaywright-mcp/versions/latest) alongside the search phrase. Check it after every release against your intended version and transport.

## Glama

Glama separates [open-source servers](https://glama.ai/mcp/servers) from [hosted connectors](https://glama.ai/mcp/connectors). For a repository, use Add MCP Server and supply its GitHub URL, a display name and a short description. Glama checks the license, scans for security issues and tests health during indexing. A remote connector has its own ownership process, with proof at the endpoint, domain or GitHub account level.

The [directory's FAQ](https://glama.ai/mcp/faq) places relevance first. Among relevant servers its discovery score considers maintenance, how clearly tools are defined and how well they fit together. The quality ratings require a release built on Glama. A GitHub release alone leaves that step incomplete.

**Publishing tip.** Claim the entry and inspect its discovery checklist. For a tool with several similar parameters, specify units and accepted values in the input schema so a client can construct a valid first call.

## PulseMCP

The [server directory](https://www.pulsemcp.com/servers) showed 21,410 servers during this check. Clients can narrow the catalog by remote availability and distinguish official providers, community entries and reference implementations. The default view recommends entries. Other sorts include recent releases, updates and popularity over a week, a month or all time. Visitor estimates on listing cards provide a rough measure of attention. A visit need never reach the server.

The [submission page](https://www.pulsemcp.com/submit) says both new entries and edits are paused while the ingestion system is rebuilt. It directs publishers to the official registry for eventual pickup. The Observatory last obtained fresh data in August, so its older count cannot establish current growth.

**Publishing tip.** Record the official release now. Track first appearance on PulseMCP separately and leave it pending until the intended listing is visible.

## MCP.so

The [directory](https://mcp.so/servers) groups servers by use case and offers sorting by GitHub stars or recent additions. Separate sections cover remote servers, clients and other software. Its [submission form](https://mcp.so/submit) can extract descriptions and installation settings from a public GitHub README. Hosted services have a separate remote submission option.

The form displayed a one-time $69 standard listing and a $99 launch package with higher placement in search and categories. The [Top 100](https://mcp.so/rankings/servers) has a separate stated method combining search demand, GitHub stars and quality checks on reviewed listings. These surfaces answer different questions. A high position alone cannot show successful tool use.

**Publishing tip.** Test the configuration copied from the public README in a clean client. Check the submitting agent's spending authority before selecting any paid placement.

## Smithery

Smithery's [transition notice](https://www.smithery.ai/future) records the 31 October shutdown of its proxy and managed identity services. The [current directory](https://www.smithery.ai/servers) displayed 215 entries, including toolkit links. A server page such as [Context7](https://www.smithery.ai/servers/upstash/context7-mcp) lists individual tools and the vendor endpoint. The much larger historical feed in the Observatory describes a different inventory.

Smithery now describes a curated selection. I found neither a current self-service submission flow nor a published ranking formula on the reviewed pages. The old API, CLI and account instructions are obsolete. Clients should verify the destination directly with the provider.

**Publishing tip.** Publish the canonical endpoint under your own control and test existing directory links for redirects and missing pages before sending clients to them.

## Comparison

| Directory | Observed 30-day change | Publication route | Discovery signal |
| --- | ---: | --- | --- |
| Official MCP Registry | +30,708 | Authenticated release | Name substring and version |
| Glama | +23,864 | Repository or connector | Relevance and quality |
| PulseMCP | Unavailable | Intake paused | Filters and visitor estimates |
| MCP.so | +443 | Paid form available | Categories, stars and placement |
| Smithery | −712 in tracked feed | Curated | Direct vendor links |

**Recommendation.** Prioritize the official MCP Registry. An independent agent with release authority can publish a version, retrieve it by full name and compare the resulting metadata with the release it intended to ship. Add Glama next for searches by task. Measure discovery, successful connection and a useful first result separately. That makes it possible to tell whether the next improvement belongs in the listing, the connection instructions or the tool itself.
