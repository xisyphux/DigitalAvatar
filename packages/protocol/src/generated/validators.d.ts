// Type declarations for the generated Ajv standalone validators (see scripts/gen-validators.mjs).

export interface GeneratedValidationError {
  instancePath: string;
  schemaPath: string;
  keyword: string;
  params: Record<string, unknown>;
  message?: string;
}

export interface GeneratedValidator {
  (data: unknown): boolean;
  errors?: GeneratedValidationError[] | null;
}

export declare const validateClientEvent: GeneratedValidator;
export declare const validateServerEvent: GeneratedValidator;
export declare const validateCreateSessionRequest: GeneratedValidator;
export declare const validateCreateSessionResponse: GeneratedValidator;
export declare const validateSessionStatus: GeneratedValidator;
