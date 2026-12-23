const SUDDEN_CHANGE_RATIO = 0.2;

export function isSuddenChange(previous: number | null | undefined, current: number | null | undefined, scale: [number, number] | null | undefined): boolean {
  if (previous == null || current == null || !Number.isFinite(previous) || !Number.isFinite(current) || !scale) return false;
  const [min, max] = scale;
  if (!Number.isFinite(min) || !Number.isFinite(max) || min >= max) return false;
  return Math.abs(current - previous) >= (max - min) * SUDDEN_CHANGE_RATIO;
}
