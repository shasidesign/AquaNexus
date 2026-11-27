import React, { useState } from 'react';
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { Alert, api } from '../api';
import { colors, space } from '../theme';

const LABEL: Record<string, string> = {
  dissolved_oxygen: 'Dissolved oxygen',
  do_sat_pct: 'Oxygen saturation',
  nh3_unionized: 'Toxic ammonia (NH3)',
  ammonia_tan: 'Total ammonia',
  ph: 'pH',
  temperature: 'Temperature',
};

export function describe(alert: Alert): string {
  if (alert.kind === 'sensor') {
    return 'Sensor problem: readings are missing, impossible or stuck';
  }

  const explanation = alert.explanation?.[0];

  if (explanation?.channel) {
    return `${LABEL[explanation.channel] ?? explanation.channel} is ${explanation.direction} normal for this pond (${Math.abs(explanation.peak_z ?? 0).toFixed(1)}σ)`;
  }

  return explanation?.rule === 'below critical floor'
    ? 'Dissolved oxygen is below the critical floor'
    : 'Unusual water readings';
}

const fmt = (iso: string) =>
  new Date(iso).toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });

export default function AlertCard({
  alert,
  onChanged,
}: {
  alert: Alert;
  onChanged: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const run = async (fn: (id: number) => Promise<Alert>) => {
    if (busy) return;

    setBusy(true);
    setActionError(null);

    try {
      await fn(alert.id);
      await onChanged();
    } catch (error) {
      setActionError(
        error instanceof Error ? error.message : 'Could not update this alert',
      );
    } finally {
      setBusy(false);
    }
  };

  const tone =
    alert.severity === 'critical'
      ? colors.alarm
      : alert.severity === 'warning'
        ? colors.amber
        : colors.inkSoft;

  const active =
    alert.status === 'open' || alert.status === 'acknowledged';

  return (
    <View style={[s.card, { borderLeftColor: tone }]}>
      <Text style={s.title}>{describe(alert)}</Text>
      <Text style={s.meta}>
        {fmt(alert.start_ts)} to {fmt(alert.end_ts)} · {alert.status.replace('_', ' ')}
      </Text>

      {actionError && <Text style={s.error}>{actionError}</Text>}

      {busy && (
        <ActivityIndicator color={colors.pond} style={{ marginTop: space.sm }} />
      )}

      {active && !busy && (
        <View style={s.row}>
          {alert.status === 'open' && (
            <Btn label="Acknowledge" onPress={() => void run(api.acknowledge)} />
          )}
          <Btn label="Resolve" onPress={() => void run(api.resolve)} />
          {alert.kind === 'water' && (
            <Btn
              label="False alarm"
              onPress={() => void run(api.falseAlarm)}
              quiet
            />
          )}
        </View>
      )}
    </View>
  );
}

function Btn({
  label,
  onPress,
  quiet,
}: {
  label: string;
  onPress: () => void;
  quiet?: boolean;
}) {
  return (
    <Pressable
      onPress={onPress}
      style={[s.btn, quiet && s.btnQuiet]}
      accessibilityRole="button"
    >
      <Text style={[s.btnText, quiet && { color: colors.inkSoft }]}>
        {label}
      </Text>
    </Pressable>
  );
}

const s = StyleSheet.create({
  card: {
    backgroundColor: colors.card,
    borderRadius: 10,
    padding: space.md,
    marginBottom: space.sm,
    borderLeftWidth: 4,
  },
  title: { color: colors.ink, fontSize: 16, fontWeight: '600' },
  meta: { color: colors.inkSoft, fontSize: 13, marginTop: space.xs },
  error: { color: colors.alarm, fontSize: 13, marginTop: space.sm },
  row: {
    flexDirection: 'row',
    gap: space.sm,
    marginTop: space.md,
    flexWrap: 'wrap',
  },
  btn: {
    backgroundColor: colors.pond,
    paddingVertical: 8,
    paddingHorizontal: 14,
    borderRadius: 8,
  },
  btnQuiet: {
    backgroundColor: 'transparent',
    borderWidth: 1,
    borderColor: colors.line,
  },
  btnText: { color: '#fff', fontWeight: '600', fontSize: 14 },
});
