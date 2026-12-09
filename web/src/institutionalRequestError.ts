/** Show validation messages and field paths, never echoed input or credentials. */
export function institutionalRequestError(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.flatMap(item => {
      if (!item || typeof item.msg !== 'string') return [];
      const path = Array.isArray(item.loc) ? item.loc.filter((part: unknown) => typeof part === 'string' || typeof part === 'number').join('.') : '';
      return [`${path ? path + ': ' : ''}${item.msg}`];
    });
    if (messages.length) return messages.join(' · ');
  }
  if (detail && typeof detail === 'object') {
    for (const key of ['message', 'reason', 'error']) {
      const value = (detail as Record<string, unknown>)[key];
      if (typeof value === 'string' && value.trim()) return value;
    }
  }
  return fallback;
}
