// Run the embedded phone code unchanged. WebCrypto is real, USB and WebAuthn are fixtures.
import assert from "node:assert/strict";
import { createDecipheriv, hkdfSync, randomBytes, webcrypto } from "node:crypto";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const page = readFileSync(new URL("../main/static/index.html", import.meta.url), "utf8");
const source = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const b64 = (bytes) => Buffer.from(bytes).toString("base64url");
const raw = (s) => Buffer.from(s, "base64url");
const boot = b64(randomBytes(32));
const rp = "espkm.test";

async function flow(mode) {
  // Direct enrollment repeats the fixed vector from the C interoperability test.
  const direct = mode === "direct";
  const sequence = (start, n) => Buffer.from(Array.from({length:n}, (_, i) => start + i));
  const password = direct ? "correct-Horse-battery-staple-42!" : "synthetic-only \\A!0 $%~";
  const id = direct ? sequence(160, 16) : randomBytes(48);
  const prf = direct ? sequence(0, 32) : randomBytes(32);
  const derived = Buffer.from(hkdfSync("sha256", prf, Buffer.alloc(0), "espkm-vault-v1/aes-256-gcm", 32));
  const results = [];
  const fields = new Map();
  const requests = [];
  const ceremonies = [];
  let configured = false;
  let poll;
  let mac_state = "unknown";
  let hid_ready = true;
  const refresh = async () => { poll(); await new Promise(setImmediate); };
  const field = (name) => fields.get(name);
  for (const [, name] of page.matchAll(/ id="([^"]+)"/g)) {
    fields.set(name, {
      value: "",
      classList: { toggle(name, on) { this[name] = on; }, add() {}, remove() {} },
      addEventListener(event, fn) { this[event] = fn; },
    });
  }
  function credential(creation, request) {
    ceremonies.push({ creation, request });
    return {
      type: "public-key", id: b64(id), rawId: id,
      response: {
        clientDataJSON: randomBytes(30), attestationObject: randomBytes(50),
        authenticatorData: randomBytes(37), signature: randomBytes(70),
        userHandle: Buffer.from("espkm"),
      },
      getClientExtensionResults() {
        if (mode === "unsupported") return {};
        if (mode === "fallback" && creation) return { prf: { enabled: true } };
        const first = Uint8Array.from(prf).buffer;
        results.push(new Uint8Array(first));
        return { prf: { results: { first } } };
      },
    };
  }
  async function fetch(path, init) {
    const body = init.body && JSON.parse(init.body);
    requests.push({ path, body });
    let data = { ok: true };
    if (path === "/api/status") {
      data = { configured, has_bootstrap_token: !configured, hid_ready, mac_state };
    } else if (path === "/api/enroll/options") {
      data = { options: {
        challenge: b64(randomBytes(40)), rp: { id: rp, name: "ESPKM" },
        user: { id: "ZXNwa20", name: "espkm", displayName: "ESPKM" },
        excludeCredentials: [], authenticatorSelection: { userVerification: "required" },
      } };
    } else if (path === "/api/enroll") {
      configured = true;
    } else if (path === "/api/assert/options") {
      data = { options: {
        challenge: b64(randomBytes(40)), rpId: rp, userVerification: "required",
        allowCredentials: [{ type: "public-key", id: b64(id) }],
      } };
    }
    return { ok: true, json: async () => data };
  }
  runInNewContext(source, {
    fetch, Uint8Array, TextEncoder, atob, btoa,
    crypto: {
      subtle: webcrypto.subtle,
      getRandomValues(bytes) {
        if (!direct || bytes.length !== 12) return webcrypto.getRandomValues(bytes);
        bytes.set(sequence(16, 12));
        return bytes;
      },
    },
    document: { getElementById: field },
    navigator: { credentials: {
      create: async ({ publicKey }) => credential(true, publicKey),
      get: async ({ publicKey }) => credential(false, publicKey),
    } },
    setTimeout() {}, setInterval(fn) { poll = fn; },
  });
  await new Promise(setImmediate);
  field("bootstrapToken").value = boot;
  field("macPassword").value = "bad\ninput";
  await field("enrollBtn").click();
  assert.equal(field("macPassword").value, "");
  assert.equal(ceremonies.length, 0);
  assert.deepEqual(requests.map((r) => r.path), ["/api/status"]);

  field("macPassword").value = password;
  await field("enrollBtn").click();
  assert.equal(field("macPassword").value, "");
  if (mode === "unsupported") {
    assert.match(field("msg").textContent, /PRF is required/);
    assert.ok(!configured);
    assert.equal(requests.at(-1).path, "/api/enroll/options");
    console.log("PASS unsupported PRF rejected, no enrollment submitted");
    return;
  }
  assert.equal(field("msg").className, "msg ok", field("msg").textContent);
  assert.equal(field("bootstrapToken").value, "");
  const registration = requests.find((r) => r.path === "/api/enroll").body;
  assert.deepEqual(Object.keys(registration).sort(), ["bootstrap_token", "credential", "encrypted_secret"]);
  assert.equal(registration.bootstrap_token, boot);
  assert.equal(registration.credential.rawId, b64(id));
  assert.equal(ceremonies.length, mode === "fallback" ? 2 : 1);
  assert.equal(ceremonies[0].request.authenticatorSelection.userVerification, "required");
  assert.equal(Buffer.from(ceremonies[0].request.user.id).toString(), "espkm");
  if (mode === "fallback") {
    const fallback = ceremonies[1].request;
    assert.equal(fallback.rpId, rp);
    assert.equal(fallback.userVerification, "required");
    assert.equal(fallback.challenge.length, 32);
    assert.equal(b64(fallback.allowCredentials[0].id), b64(id));
  }

  // Check WebCrypto's output with a separate HKDF and AES-GCM implementation.
  const ct = raw(registration.encrypted_secret.ciphertext);
  const iv = raw(registration.encrypted_secret.iv);
  assert.equal(iv.length, 12);
  if (direct) {
    assert.equal(ct.toString("hex"), "4b322fa4f3cc6306e2d3320181ffd1738e5ae48f9a76b7cb1c599144a83e8399"
      + "304f5f0497c86f51f01bd58f819c6559");
  }
  const decrypt = createDecipheriv("aes-256-gcm", derived, iv);
  decrypt.setAAD(id);
  decrypt.setAuthTag(ct.subarray(-16));
  const opened = Buffer.concat([decrypt.update(ct.subarray(0, -16)), decrypt.final()]);
  assert.equal(opened.toString(), password);
  const unlock = field("unlockBtn"), lock = field("lockBtn"), checkbox = field("allowUnknown");
  assert.ok(unlock.disabled && !lock.disabled && !checkbox.disabled);
  assert.equal(field("overrideWell").classList.hidden, false);
  const before = requests.length;
  await unlock.click();
  assert.equal(requests.length, before);
  checkbox.checked = true;
  checkbox.change();
  assert.ok(!unlock.disabled);
  mac_state = "unlocked";
  await refresh();
  assert.ok(unlock.disabled && !lock.disabled && !checkbox.checked);
  assert.equal(unlock.textContent, "Mac is Already Unlocked");
  assert.ok(field("overrideWell").classList.hidden);
  mac_state = "unknown";
  hid_ready = false;
  await refresh();
  assert.ok(unlock.disabled && lock.disabled && checkbox.disabled);
  hid_ready = true;
  await refresh();
  checkbox.checked = true;
  checkbox.change();
  await unlock.click();
  assert.ok(!checkbox.checked && unlock.disabled);
  mac_state = "locked";
  await refresh();
  assert.ok(!unlock.disabled && unlock.classList.primary && field("overrideWell").classList.hidden);
  await unlock.click();
  const actions = requests.filter(r => ["/api/assert/options", "/api/unlock"].includes(r.path));
  assert.deepEqual(actions.map(r => r.body.allow_unknown), [true, true, undefined, undefined]);
  for (const { body } of actions.filter(r => r.path === "/api/unlock")) {
    assert.equal(body.key_b64, b64(derived));
    assert.equal(body.credential.response.userHandle, b64(Buffer.from("espkm")));
  }
  mac_state = "unlocked";
  await refresh();
  await lock.click();
  const lockRequest = requests.findLast(r => r.path === "/api/lock");
  assert.deepEqual(Object.keys(lockRequest.body), ["credential"]);
  assert.equal(ceremonies.at(-1).request.extensions, undefined);
  for (const { request } of ceremonies.slice(0, -1)) {
    assert.equal(Buffer.from(request.extensions.prf.eval.first).toString(), "espkm-vault-v1");
  }
  for (const { body, path } of requests) {
    const wire = JSON.stringify(body ?? {});
    assert.ok(!wire.includes(b64(prf)) && !wire.includes("ExtensionResults"));
    assert.ok(!wire.includes(JSON.stringify(password).slice(1, -1)));
    if (path !== "/api/unlock") assert.ok(!wire.includes(b64(derived)));
  }
  assert.ok(results.every((result) => result.every((v) => v === 0)), "PRF buffer survived use");
  console.log("PASS " + mode + " PRF enrollment, interoperable seal, unlock key and keyless lock");
}

for (const mode of ["direct", "fallback", "unsupported"]) await flow(mode);
