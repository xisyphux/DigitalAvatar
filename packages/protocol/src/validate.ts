import {
  type GeneratedValidator,
  validateClientEvent as clientValidator,
  validateCreateSessionRequest as createRequestValidator,
  validateCreateSessionResponse as createResponseValidator,
  validateServerEvent as serverValidator,
  validateSessionStatus as statusValidator,
} from "./generated/validators.js";
import type {
  ClientEvent,
  CreateSessionRequest,
  CreateSessionResponse,
  ServerEvent,
  SessionStatus,
} from "./types.js";

export type ValidationResult<T> = { ok: true; value: T } | { ok: false; errors: string[] };

export type EventDirection = "client" | "server";

function run<T>(validator: GeneratedValidator, data: unknown): ValidationResult<T> {
  if (validator(data)) {
    return { ok: true, value: data as T };
  }
  const errors = (validator.errors ?? []).map(
    (err) => `${err.instancePath || "/"} ${err.message ?? err.keyword}`.trim(),
  );
  return { ok: false, errors: errors.length > 0 ? errors : ["invalid"] };
}

/**
 * Validates an event against the JSON Schema exported from the Python models.
 * `direction` selects the union: events sent by the client (`ClientEvent`) or by the server
 * (`ServerEvent`). Unknown fields are allowed (forward compatibility); unknown types are rejected.
 */
export function validateEvent(data: unknown, direction: "client"): ValidationResult<ClientEvent>;
export function validateEvent(data: unknown, direction: "server"): ValidationResult<ServerEvent>;
export function validateEvent(
  data: unknown,
  direction: EventDirection,
): ValidationResult<ClientEvent> | ValidationResult<ServerEvent>;
export function validateEvent(
  data: unknown,
  direction: EventDirection,
): ValidationResult<ClientEvent> | ValidationResult<ServerEvent> {
  return direction === "client" ? run<ClientEvent>(clientValidator, data) : run<ServerEvent>(serverValidator, data);
}

export function validateClientEvent(data: unknown): ValidationResult<ClientEvent> {
  return run<ClientEvent>(clientValidator, data);
}

export function validateServerEvent(data: unknown): ValidationResult<ServerEvent> {
  return run<ServerEvent>(serverValidator, data);
}

export function validateCreateSessionRequest(data: unknown): ValidationResult<CreateSessionRequest> {
  return run<CreateSessionRequest>(createRequestValidator, data);
}

export function validateCreateSessionResponse(data: unknown): ValidationResult<CreateSessionResponse> {
  return run<CreateSessionResponse>(createResponseValidator, data);
}

export function validateSessionStatus(data: unknown): ValidationResult<SessionStatus> {
  return run<SessionStatus>(statusValidator, data);
}
