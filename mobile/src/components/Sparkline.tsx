import React from 'react';
import Svg, { Polygon, Polyline } from 'react-native-svg';
import { colors } from '../theme';

interface Props {
  values: (number | null)[];
  band?: ({ lo: number; hi: number } | null)[]; // learned normal band, aligned with values
  width: number;
  height: number;
}

/** Readings as a line over the pond's learned normal band. The band is the visible proof of self-calibration. */
export default function Sparkline({ values, band, width, height }: Props) {
  const pad = 6;
  const nums = values.filter((v): v is number => v !== null);
  const bandNums = (band ?? []).flatMap((b) => (b ? [b.lo, b.hi] : []));
  const all = [...nums, ...bandNums];
  if (all.length < 2) return <Svg width={width} height={height} />;
  const min = Math.min(...all);
  const max = Math.max(...all);
  const span = max - min || 1;
  const n = values.length;
  const x = (i: number) => pad + (i / Math.max(n - 1, 1)) * (width - 2 * pad);
  const y = (v: number) => height - pad - ((v - min) / span) * (height - 2 * pad);

  const upper: string[] = [];
  const lower: string[] = [];
  (band ?? []).forEach((b, i) => {
    if (!b) return;
    upper.push(`${x(i)},${y(b.hi)}`);
    lower.unshift(`${x(i)},${y(b.lo)}`);
  });
  const line = values.flatMap((v, i) => (v === null ? [] : [`${x(i)},${y(v)}`])).join(' ');

  return (
    <Svg width={width} height={height}>
      {upper.length > 1 && <Polygon points={[...upper, ...lower].join(' ')} fill={colors.pondLight} />}
      <Polyline points={line} fill="none" stroke={colors.pond} strokeWidth={2} strokeLinejoin="round" />
    </Svg>
  );
}
