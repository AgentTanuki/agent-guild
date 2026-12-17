// Fictional examples. No network, signer, wallet or live approval.
export const at = 1900000000000;
export const makeRequest = (orderId = "job-a", name = "summary") => ({
  orderId,
  merchantId: "provider-a",
  method: "GET",
  url: "https://seller.example/task?name=" + name,
});

export function option() {
  return {
    scheme: "exact",
    network: "eip155:8453",
    asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    amount: "10000",
    payTo: "0x" + "21".repeat(20),
    maxTimeoutSeconds: 300,
    extra: { name: "USD Coin", version: "2" },
  };
}

export function approval() {
  return {
    state: "approved", revision: "v1", expiresAtMs: at + 9000,
    request: makeRequest(), requirements: option(),
  };
}

export function exampleQuote(url = makeRequest().url) {
  const queryParams = Object.fromEntries(new URL(url).searchParams);
  const input = { type: "http", method: "GET", queryParams };
  const schema = { properties: { input: { properties: {
    queryParams: { type: "object", required: ["name"] },
  } } } };
  return {
    x402Version: 2, resource: { url }, accepts: [option()],
    extensions: { bazaar: { info: { input }, schema } },
  };
}

export function context(q = exampleQuote()) {
  return { paymentRequired: q, selectedRequirements: q.accepts[0] };
}
