import React, { useCallback, useState } from 'react';
import { RefreshControl, ScrollView, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useFocusEffect } from '@react-navigation/native';
import { Alert, api, Baseline, PondStatus, Reading } from '../api';
import AlertCard from '../components/AlertCard';
import Sparkline from '../components/Sparkline';
import { colors, space } from '../theme';
import type { RootStackParamList } from '../../App';

type Props = NativeStackScreenProps<RootStackParamList, 'PondDetail'>;

const fmt = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? '–' : v.toFixed(d));

export default function PondDetailScreen({ route }: Props) {
  const { pondId } = route.params;
  const { width } = useWindowDimensions();
  const [status, setStatus] = useState<PondStatus | null>(null);
  const [readings, setReadings] = useState<Reading[]>([]);
  const [baseline, setBaseline] = useState<Baseline | null>(null);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [st, rd, bl, al] = await Promise.all([
        api.status(pondId), api.readings(pondId, 192), api.baseline(pondId), api.alerts(undefined, pondId),
      ]);
      setStatus(st); setReadings(rd); setBaseline(bl);
      setAlerts(al.filter((a) => a.status === 'open' || a.status === 'acknowledged'));
    } finally {
      setLoading(false);
    }
  }, [pondId]);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  const bandFor = (ts: string) => baseline?.band.find((b) => b.hour === new Date(ts).getUTCHours()) ?? null;
  const last = status?.latest;

  return (
    <ScrollView style={{ backgroundColor: colors.silt }} contentContainerStyle={{ padding: space.md }}
      refreshControl={<RefreshControl refreshing={loading} onRefresh={load} tintColor={colors.pond} />}>
      <View style={s.panel}>
        <Text style={s.h}>Dissolved oxygen, last 48 hours</Text>
        <Sparkline width={width - 2 * space.md - 2 * space.md} height={140}
          values={readings.map((r) => r.dissolved_oxygen)} band={readings.map((r) => bandFor(r.ts))} />
        <Text style={s.note}>
          {baseline?.ready
            ? `Shaded area is what this pond normally does at each hour (${Math.round(baseline.confidence * 100)}% learned from its own history).`
            : 'Shaded area is a generic starting estimate. It tightens as this pond’s history builds up.'}
        </Text>
      </View>

      <View style={s.grid}>
        {[['Temperature', fmt(last?.temperature), '°C'], ['Oxygen', fmt(last?.dissolved_oxygen), 'mg/L'],
          ['pH', fmt(last?.ph, 2), ''], ['Total ammonia', fmt(last?.ammonia_tan, 2), 'mg/L']].map(([k, v, u]) => (
          <View key={k} style={s.tile}>
            <Text style={s.tileK}>{k}</Text>
            <Text style={s.tileV}>{v}<Text style={s.tileU}> {u}</Text></Text>
          </View>
        ))}
      </View>

      <Text style={[s.h, { marginTop: space.md, marginBottom: space.sm }]}>Open alerts</Text>
      {alerts.length === 0 && <Text style={s.note}>No open alerts. Readings are inside this pond’s normal range.</Text>}
      {alerts.map((a) => <AlertCard key={a.id} alert={a} onChanged={load} />)}
      {readings.some((r) => r.is_simulated) && <Text style={[s.note, { marginTop: space.md }]}>These readings are simulated.</Text>}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  panel: { backgroundColor: colors.card, borderRadius: 12, padding: space.md },
  h: { color: colors.ink, fontSize: 16, fontWeight: '600', marginBottom: space.sm },
  note: { color: colors.inkSoft, fontSize: 13, lineHeight: 18, marginTop: space.sm },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: space.sm, marginTop: space.md },
  tile: { backgroundColor: colors.card, borderRadius: 12, padding: space.md, width: '48%' },
  tileK: { color: colors.inkSoft, fontSize: 13 },
  tileV: { color: colors.ink, fontSize: 24, fontWeight: '600', marginTop: 2 },
  tileU: { color: colors.inkSoft, fontSize: 13, fontWeight: '400' },
});
