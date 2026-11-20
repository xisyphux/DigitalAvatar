import type { TokenSaveResult } from "./api.js";

/** Storage primitives; production uses Electron `safeStorage` + a 0600 file in `userData`. */
export interface VaultBackend {
  /** False when the OS keychain is unavailable (e.g. Linux without a secret service). */
  isAvailable(): boolean;
  encrypt(plain: string): Uint8Array;
  decrypt(data: Uint8Array): string;
  read(): Promise<Uint8Array | null>;
  write(data: Uint8Array): Promise<void>;
  remove(): Promise<void>;
}

export const MAX_TOKEN_LENGTH = 4096;
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;

/** Accepts untrusted IPC input; returns the trimmed token or `null`. */
export function validateToken(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const token = value.trim();
  if (!token || token.length > MAX_TOKEN_LENGTH || CONTROL_CHARS.test(token)) return null;
  return token;
}

export interface TokenVault {
  load(): Promise<string | null>;
  save(value: unknown): Promise<TokenSaveResult>;
  clear(): Promise<void>;
}

/** Never stores the token unencrypted: without a keychain, `save` reports `persisted: false`. */
export function createTokenVault(backend: VaultBackend): TokenVault {
  return {
    async load() {
      if (!backend.isAvailable()) return null;
      const data = await backend.read();
      if (!data) return null;
      try {
        return validateToken(backend.decrypt(data));
      } catch {
        // Unreadable (e.g. keychain reset): drop it so the user is asked again.
        await backend.remove().catch(() => undefined);
        return null;
      }
    },
    async save(value) {
      const token = validateToken(value);
      if (!token) return { persisted: false, reason: "令牌格式无效" };
      if (!backend.isAvailable()) {
        return { persisted: false, reason: "系统钥匙串不可用，令牌只保存在内存中" };
      }
      await backend.write(backend.encrypt(token));
      return { persisted: true };
    },
    async clear() {
      await backend.remove();
    },
  };
}
