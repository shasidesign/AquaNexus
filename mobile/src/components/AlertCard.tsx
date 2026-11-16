import React, { useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import { Alert, api } from '../api';
import { colors, space } from '../theme';

const LABEL: Record<string, string> = {
  dissolved_oxygen: 'Dissolved oxygen', do_sat_pct: 'Oxygen saturation', nh3_unionized: 'Toxic ammonia (NH3)',
  ammonia_tan: 'Total ammonia', ph: 'pH', temperature: 'Temperature',
};

export function describe(a: Alert): string {
  if (a.kind === 'sensor') return 'Sensor problem: readings are missing, impossible or stuck';
  const e = a.explanation[0];
  if (e?.channel) return `${LABEL[e.channel] ?? e.channel} is ${e.direction} normal for this pond (${Math.abs(e.peak_z ?? 0).toFixed(1)}σ)`;
  return e?.rule === 'below critical floor' ? 'Dissolved oxygen is below the critical floor' : 'Unusual water readings';
}

const fmt = (iso: string) => new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });

export default function AlertCard({ alert, onChanged }: { alert: Alert; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const run = async (fn: (id: number) => Promise<Alert>) => {
    setBusy(true);
    try { await fn(alert.id); onChanged(); } finally { setBusy(false); }
  };
  const tone = alert.severity === 'critical' ? colors.alarm : alert.severity === 'warning' ? colors.amber : colors.inkSoft;
  const active = alert.status === 'open' || alert.status === 'acknowledged';

  return (
    <View style={[s.card, { borderLeftColor: tone }]}>
      <Text style={s.title}>{describe(alert)}</Text>
      <Text style={s.meta}>{fmt(alert.start_ts)} to {fmt(alert.end_ts)} · {alert.status.replace('_', ' ')}</Text>
      {busy && <ActivityIndicator color={colors.pond} style={{ marginTop: space.sm }} />}
      {active && !busy && (
        <View style={s.row}>
          {alert.status === 'open' && <Btn label="Acknowledge" onPress={() => run(api.acknowledge)} />}
          <Btn label="Resolve" onPress={() => run(api.resolve)} />
          {alert.kind === 'water' && <Btn label="False alarm" onPress={() => run(api.falseAlarm)} quiet />}
        </View>
      )}
    </View>
  );
}

function Btn({ label, onPress, quiet }: { label: string; onPress: () => void; quiet?: boolean }) {
  return (
    <Pressable onPress={onPress} style={[s.btn, quiet && s.btnQuiet]} accessibilityRole="button">
      <Text style={[s.btnText, quiet && { color: colors.inkSoft }]}>{label}</Text>
    </Pressable>
  );
}

const s = StyleSheet.create({
  card: { backgroundColor: colors.card, borderRadius: 10, padding: space.md, marginBottom: space.sm, borderLeftWidth: 4 },
  title: { color: colors.ink, fontSize: 16, fontWeight: '600' },
  meta: { color: colors.inkSoft, fontSize: 13, marginTop: space.xs },
  row: { flexDirection: 'row', gap: space.sm, marginTop: space.md, flexWrap: 'wrap' },
  btn: { backgroundColor: colors.pond, paddingVertical: 8, paddingHorizontal: 14, borderRadius: 8 },
  btnQuiet: { backgroundColor: 'transparent', borderWidth: 1, borderColor: colors.line },
  btnText: { color: '#fff', fontWeight: '600', fontSize: 14 },
});
