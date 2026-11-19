const ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";

export type RandomSource = () => number;

/** Random [A-Za-z0-9]{length} string. `random` must return values in [0, 1). */
export function randomAlnum(length: number, random: RandomSource = Math.random): string {
  let out = "";
  for (let i = 0; i < length; i++) out += ALNUM[Math.floor(random() * ALNUM.length) % ALNUM.length];
  return out;
}

/** UUID v4 (36 chars) — satisfies the protocol identifier pattern `[A-Za-z0-9_-]{1,64}`. */
export function newId(): string {
  return crypto.randomUUID();
}
