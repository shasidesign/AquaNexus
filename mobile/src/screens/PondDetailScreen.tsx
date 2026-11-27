import React, { useCallback, useState } from 'react';
import {
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from 'react-native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useFocusEffect } from '@react-navigation/native';
import { Alert, api, ApiError, Baseline, PondStatus, Reading } from '../api';
import { useAuth } from '../auth';
import AlertCard from '../components/AlertCard';
import Sparkline from '../components/Sparkline';
import { colors, space } from '../theme';
import type { RootStackParamList } from '../../App';

type Props = NativeStackScreenProps<RootStackParamList, 'PondDetail'>;

const fmt = (value: number | null | undefined, digits = 1) =>
  value === null || value === undefined ? '–' : value.toFixed(digits);

export default function PondDetailScreen({ route }: Props) {
  const { pondId } = route.params;
  const { width } = useWindowDimensions();
  const { signOut } = useAuth();

  const [status, setStatus] = useState<PondStatus | null>(null);
  const [readings, setReadings] = useState<Reading[]>([]);
  const [baseline, setBaseline] = useState<Baseline | null>(null);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);

    try {
      const [nextStatus, nextReadings, nextBaseline, nextAlerts] = await Promise.all([
        api.status(pondId),
        api.readings(pondId, 192),
        api.baseline(pondId),
        api.alerts(undefined, pondId),
      ]);

      setStatus(nextStatus);
      setReadings(nextReadings);
      setBaseline(nextBaseline);
      setAlerts(
        nextAlerts.filter(
          (alert) => alert.status === 'open' || alert.status === 'acknowledged',
        ),
      );
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        await signOut();
      } else {
        setError(e instanceof Error ? e.message : 'Could not load pond details');
      }
    } finally {
      setLoading(false);
    }
  }, [pondId, signOut]);

  useFocusEffect(useCallback(() => {
    void load();
  }, [load]));

  const bandFor = (ts: string) =>
    baseline?.band.find((point) => point.hour === new Date(ts).getUTCHours()) ?? null;

  const latest = status?.latest;

  return (
    <ScrollView
      style={{ backgroundColor: colors.silt }}
      contentContainerStyle={{ padding: space.md }}
      refreshControl={
        <RefreshControl
          refreshing={loading}
          onRefresh={load}
          tintColor={colors.pond}
        />
      }
    >
      {error && <Text style={s.error}>{error}</Text>}

      <View style={s.panel}>
        <Text style={s.h}>Dissolved oxygen, last 48 hours</Text>
        <Sparkline
          width={width - 4 * space.md}
          height={140}
          values={readings.map((reading) => reading.dissolved_oxygen)}
          band={readings.map((reading) => bandFor(reading.ts))}
        />
        <Text style={s.note}>
          {baseline?.ready
            ? `Shaded area is what this pond normally does at each hour (${Math.round(baseline.confidence * 100)}% learned from its own history).`
            : 'Shaded area is a generic starting estimate. It tightens as this pond’s history builds up.'}
        </Text>
      </View>

      <View style={s.grid}>
        {[
          ['Temperature', fmt(latest?.temperature), '°C'],
          ['Oxygen', fmt(latest?.dissolved_oxygen), 'mg/L'],
          ['pH', fmt(latest?.ph, 2), ''],
          ['Total ammonia', fmt(latest?.ammonia_tan, 2), 'mg/L'],
        ].map(([label, value, unit]) => (
          <View key={label} style={s.tile}>
            <Text style={s.tileK}>{label}</Text>
            <Text style={s.tileV}>
              {value}
              <Text style={s.tileU}> {unit}</Text>
            </Text>
          </View>
        ))}
      </View>

      <Text style={[s.h, { marginTop: space.md, marginBottom: space.sm }]}>
        Open alerts
      </Text>

      {alerts.length === 0 && !error && (
        <Text style={s.note}>
          No open alerts. Readings are inside this pond’s normal range.
        </Text>
      )}

      {alerts.map((alert) => (
        <AlertCard key={alert.id} alert={alert} onChanged={load} />
      ))}

      {readings.some((reading) => reading.is_simulated) && (
        <Text style={[s.note, { marginTop: space.md }]}>
          These readings are simulated.
        </Text>
      )}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  panel: {
    backgroundColor: colors.card,
    borderRadius: 12,
    padding: space.md,
  },
  h: {
    color: colors.ink,
    fontSize: 16,
    fontWeight: '600',
    marginBottom: space.sm,
  },
  note: {
    color: colors.inkSoft,
    fontSize: 13,
    lineHeight: 18,
    marginTop: space.sm,
  },
  error: {
    color: colors.alarm,
    fontSize: 14,
    marginBottom: space.md,
  },
  grid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: space.sm,
    marginTop: space.md,
  },
  tile: {
    backgroundColor: colors.card,
    borderRadius: 12,
    padding: space.md,
    width: '48%',
  },
  tileK: { color: colors.inkSoft, fontSize: 13 },
  tileV: {
    color: colors.ink,
    fontSize: 24,
    fontWeight: '600',
    marginTop: 2,
  },
  tileU: { color: colors.inkSoft, fontSize: 13, fontWeight: '400' },
});
