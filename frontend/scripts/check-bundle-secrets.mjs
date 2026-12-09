// Fails if the production bundle contains server-only secrets or credentials.
// Run after `npm run build`: node scripts/check-bundle-secrets.mjs
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const DIST = fileURLToPath(new URL("../dist/", import.meta.url));
const PATTERNS = [
  [/service_role/i, "Supabase service-role reference"],
  [/SUPABASE_SERVICE_ROLE_KEY/, "service-role key variable"],
  [/postgres(ql)?(\+\w+)?:\/\/[^\s"']*:[^\s"'@]+@/i, "database URL with password"],
  [/STORAGE_SIGNING_SECRET|AUTH_DEV_SIGNING_SECRET|AUTH_JWT_SECRET|DATABASE_URL/, "server-only setting name"],
  [/-----BEGIN [A-Z ]*PRIVATE KEY-----/, "private key"],
];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* files(p);
    else if (/\.(js|css|html|map|json)$/.test(name)) yield p;
  }
}

let bad = 0;
for (const f of files(DIST)) {
  const text = readFileSync(f, "utf8");
  for (const [re, label] of PATTERNS) {
    if (re.test(text)) {
      console.error(`${f}: contains ${label}`);
      bad++;
    }
  }
}
if (bad) process.exit(1);
console.log("OK: no server secrets in the browser bundle.");
