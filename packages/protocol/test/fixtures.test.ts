import { describe, expect, it } from "vitest";
import { validateClientEvent, validateEvent, validateServerEvent } from "../src/index.js";
import { loadFixtures } from "./helpers.js";

const valid = loadFixtures("valid");
const invalid = loadFixtures("invalid");

describe("shared protocol fixtures", () => {
  it("found fixtures for both directions", () => {
    expect(valid.some((f) => f.direction === "client")).toBe(true);
    expect(valid.some((f) => f.direction === "server")).toBe(true);
    expect(invalid.length).toBeGreaterThan(0);
  });

  it.each(valid.map((f) => [f.name, f] as const))("accepts valid/%s", (_name, fixture) => {
    const result = validateEvent(fixture.data, fixture.direction);
    expect(result.ok ? [] : result.errors).toEqual([]);
  });

  it.each(invalid.map((f) => [f.name, f] as const))("rejects invalid/%s", (_name, fixture) => {
    const result = validateEvent(fixture.data, fixture.direction);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.errors.length).toBeGreaterThan(0);
    }
  });
});

describe("direction-specific unions", () => {
  const gesture = valid.find((f) => f.name === "client.perception.gesture");
  const trigger = valid.find((f) => f.name === "server.avatar.trigger");
  const ack = valid.find((f) => f.name === "client.session.ack");

  it("rejects client-only events as server events and vice versa", () => {
    expect(validateServerEvent(gesture?.data).ok).toBe(false);
    expect(validateClientEvent(trigger?.data).ok).toBe(false);
  });

  it("accepts session.ack in both directions", () => {
    expect(validateClientEvent(ack?.data).ok).toBe(true);
    expect(validateServerEvent(ack?.data).ok).toBe(true);
  });

  it("rejects non-object input", () => {
    expect(validateClientEvent(null).ok).toBe(false);
    expect(validateServerEvent("session.welcome").ok).toBe(false);
  });
});
