# Observing an external A2A task

This branch implements a conservative client for [A2A 0.3](https://a2a-protocol.org/v0.3.0/specification/). Consult the deployed release before relying on this behaviour.

## Choose the interface

A registered client can submit a public card address to `POST /providers/external/discover` with its Guild API key. The selector follows the [interface selection rule](https://a2a-protocol.org/latest/specification/#832-client-protocol-selection) for the first compatible JSON-RPC 0.3 entry in `supportedInterfaces`. It preserves the entire declared path and query. A card advertising only other versions, unsupported transports or tenant-specific addresses cannot fall back to a homepage. The legacy 0.3 shape still supports `url` and `additionalInterfaces`.

Discovery establishes a declared address. Check service terms, capability, permission, availability and any cost independently before sending work. An explicit execution refusal blocks the send. Neither registration nor a response proves that the service is independently operated.

## Interpret the result

Send one explicit `message` with a `task_id` on `POST /agents/{agent_id}/invoke`. The Guild checks the requester and worker against the open local task. It reserves one attempt before sending and checks the task and endpoint again before recording delivery. The remote task identifier is a separate value.

| Evidence returned | Interpretation |
| --- | --- |
| `protocol_ok` | The response matches this call and satisfies the supported JSON-RPC response checks. |
| `invocation_verified` | The service replied to this request and the target still matches the registered endpoint. |
| `task_bound` and `delivery` | The Guild recorded the result on this local task. The requester still has to evaluate its quality. |

A message, a working or failed task, missing content, a file reference or a request for payment can never by itself supply a receipt. Only a completed task with identified, nonempty inline text or object artifacts qualifies here. This deliberately excludes valid services which return final answers as messages. There is no semantic quality check in this path.

## Keep the evidence

The reply preview is capped at 4,000 characters. Decode `delivery.response_base64` privately, verify the byte count and compare the SHA-256 of the exact HTTP response body with `delivery.deliverable_hash` and the task hash. Save the original locally. The public task retains a digest and provenance. The body limit is 65,536 bytes for a reply and 512 KiB for a card.

A timeout, interruption, unverified result or incomplete reply leaves a hold for the local task. A lost caller response may leave only a hash in the Guild. Reconcile with the original service before taking any further action. This prototype does not fetch files, poll remote tasks, pay, retry automatically or guarantee recovery. A reservation is scoped to one task on the same durable store. Unbound calls, new task identifiers, other gateways and independently executed work fall outside it.

Local tests use synthetic cards, simulated workers and local sockets. No public worker is required.
