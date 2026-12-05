const VERSION = /^(\d+)\.(\d+)\.(\d+)$/;

// Whether the server's contract version is newer or older than the pinned one; null when they cannot be ordered.
export function serverSide(server: string, pinned: string): 'newer' | 'older' | null {
  const a = VERSION.exec(server)?.slice(1).map(Number);
  const b = VERSION.exec(pinned)?.slice(1).map(Number);
  if (!a || !b) return null;
  for (let i = 0; i < 3; i += 1) {
    if (a[i] !== b[i]) return a[i] > b[i] ? 'newer' : 'older';
  }
  return null;
}
