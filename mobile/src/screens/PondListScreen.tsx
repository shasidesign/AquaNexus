import React, { useCallback, useState } from 'react';
import {
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useFocusEffect } from '@react-navigation/native';
import { api, ApiError, PondStatus } from '../api';
import { useAuth } from '../auth';
import { colors, healthColor, healthLabel, space } from '../theme';
import type { RootStackParamList } from '../../App';

type Props = NativeStackScreenProps<RootStackParamList, 'Ponds'>;

export default function PondListScreen({ navigation }: Props) {
  const { signOut } = useAuth();
  const [items, setItems] = useState<PondStatus[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);

    try {
      const ponds = await api.ponds();
      const statuses = await Promise.all(ponds.map((pond) => api.status(pond.id)));
      setItems(statuses);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        await signOut();
      } else {
        setError(e instanceof Error ? e.message : 'Could not load ponds');
      }
    } finally {
      setLoading(false);
    }
  }, [signOut]);

  useFocusEffect(useCallback(() => {
    void load();
  }, [load]));

  return (
    <FlatList
      style={{ backgroundColor: colors.silt }}
      contentContainerStyle={{ padding: space.md, flexGrow: 1 }}
      data={items}
      keyExtractor={(item) => String(item.pond_id)}
      refreshControl={
        <RefreshControl
          refreshing={loading}
          onRefresh={load}
          tintColor={colors.pond}
        />
      }
      ListEmptyComponent={
        <Text style={s.empty}>
          {error ?? (loading
            ? 'Loading ponds...'
            : 'No ponds yet. Ask an admin to add a pond and start sending readings.')}
        </Text>
      }
      renderItem={({ item }) => (
        <Pressable
          style={s.card}
          onPress={() =>
            navigation.navigate('PondDetail', {
              pondId: item.pond_id,
              name: item.name,
            })
          }
        >
          <View style={s.top}>
            <Text style={s.name}>{item.name}</Text>
            <View style={[s.pill, { backgroundColor: healthColor(item.health) }]}>
              <Text style={s.pillText}>{healthLabel(item.health)}</Text>
            </View>
          </View>
          <Text style={s.meta}>
            {item.open_alerts
              ? `${item.open_alerts} open alert${item.open_alerts > 1 ? 's' : ''}`
              : 'No open alerts'}
            {'  ·  '}
            {item.engine.ready
              ? `Learned ${Math.round(item.engine.calibration_confidence * 100)}% of this pond's normal`
              : 'Still gathering history'}
          </Text>
        </Pressable>
      )}
    />
  );
}

const s = StyleSheet.create({
  card: {
    backgroundColor: colors.card,
    borderRadius: 12,
    padding: space.md,
    marginBottom: space.sm,
  },
  top: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  name: { color: colors.ink, fontSize: 18, fontWeight: '600' },
  pill: { borderRadius: 20, paddingVertical: 4, paddingHorizontal: 10 },
  pillText: { color: '#fff', fontSize: 12, fontWeight: '600' },
  meta: { color: colors.inkSoft, fontSize: 13, marginTop: space.sm },
  empty: {
    color: colors.inkSoft,
    textAlign: 'center',
    marginTop: 60,
    fontSize: 15,
    paddingHorizontal: space.lg,
  },
});
