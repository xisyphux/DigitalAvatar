import { describe, expect, it } from "vitest";
import { createTokenVault, MAX_TOKEN_LENGTH, validateToken, type VaultBackend } from "../../electron/tokenVault.js";

function fakeBackend(available = true) {
  let stored: Uint8Array | null = null;
  const backend: VaultBackend & { stored(): Uint8Array | null; corrupt(): void } = {
    isAvailable: () => available,
    // Reversible "encryption" so the test can check nothing is stored in plain text.
    encrypt: (plain) => new TextEncoder().encode([...plain].reverse().join("")),
    decrypt: (data) => {
      const text = new TextDecoder().decode(data);
      if (text.startsWith("!")) throw new Error("bad ciphertext");
      return [...text].reverse().join("");
    },
    read: async () => stored,
    write: async (data) => {
      stored = data;
    },
    remove: async () => {
      stored = null;
    },
    stored: () => stored,
    corrupt: () => {
      stored = new TextEncoder().encode("!garbage");
    },
  };
  return backend;
}

describe("token vault", () => {
  it("round-trips an encrypted token", async () => {
    const backend = fakeBackend();
    const vault = createTokenVault(backend);
    expect(await vault.save("  ct_secret  ")).toEqual({ persisted: true });
    expect(new TextDecoder().decode(backend.stored()!)).not.toContain("ct_secret");
    expect(await vault.load()).toBe("ct_secret");
    await vault.clear();
    expect(await vault.load()).toBeNull();
  });

  it("never stores without a keychain", async () => {
    const backend = fakeBackend(false);
    const vault = createTokenVault(backend);
    const result = await vault.save("ct_secret");
    expect(result.persisted).toBe(false);
    expect(backend.stored()).toBeNull();
    expect(await vault.load()).toBeNull();
  });

  it("rejects malformed IPC input", async () => {
    const vault = createTokenVault(fakeBackend());
    for (const value of [42, null, "", "   ", "a\nb", "x".repeat(MAX_TOKEN_LENGTH + 1)]) {
      expect((await vault.save(value)).persisted).toBe(false);
    }
    expect(validateToken("x".repeat(MAX_TOKEN_LENGTH))).not.toBeNull();
  });

  it("drops an undecryptable token", async () => {
    const backend = fakeBackend();
    backend.corrupt();
    expect(await createTokenVault(backend).load()).toBeNull();
    expect(backend.stored()).toBeNull();
  });
});
