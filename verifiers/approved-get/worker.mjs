// The parent supplies only a temporary, private journal and a simulated job.
import { createInterface } from "node:readline";
import { createApprovedGetHook } from "../../sdk/agentguild_approved_get.mjs";
import { reviewReservation } from "../../sdk/agentguild_review_once.mjs";
import { approval, context, makeRequest, at } from "./fixture.mjs";

const input = createInterface({ input: process.stdin });
console.log("ready");
for await (const line of input) {
  const { path, identity, orderId, crash, reject } = JSON.parse(line);
  const request = makeRequest(orderId);
  let reviews = 0;
  const guard = createApprovedGetHook({
    request,
    readApproval: () => ({ ...approval(), request: makeRequest(orderId) }),
    reserveReview: reviewReservation(path, identity),
    policy: () => {
      reviews++;
      if (crash) process.exit(77);
      if (reject) return { abort: true, reason: "test only" };
    },
    now: () => at,
  });
  const result = await guard(context());
  console.log(JSON.stringify({ reviews, held: result?.abort === true }));
  break;
}
