import { useMemo } from 'react';
import { useThemeColors } from './useThemeColors';

// itemStyle matters: without it the value line keeps recharts' dark default
// and is unreadable on the dark card. cursor replaces the default light grey
// rect, which read as a second bar rather than a hover highlight (#592).
export function useChartTooltipStyle() {
  const theme = useThemeColors();
  return useMemo(() => ({
    contentStyle: {
      backgroundColor: theme.card,
      border: `1px solid ${theme.border}`,
      borderRadius: 8,
      color: theme.foreground,
    },
    labelStyle: { color: theme.foreground },
    itemStyle: { color: theme.foreground },
    cursor: { fill: theme.border, opacity: 0.3 },
  }), [theme.card, theme.border, theme.foreground]);
}
