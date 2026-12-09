// Dashboard names are independent of broker symbols and API routing keys.
export const instrumentLabel = (value: string) => value.replace(/\bXAUUSD\b/g, 'XAUUSDT');
