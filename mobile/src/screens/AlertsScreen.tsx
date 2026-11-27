import React, { useCallback, useState } from 'react';
import {
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { Alert, api, ApiError } from '../api';
import { useAuth } from '../auth';
import AlertCard from '../components/AlertCard';
import { colors, space } from '../theme';

const FILTERS = [
  { key: 'open', label: 'Open' },
  { key: 'acknowledged', label: 'Acknowledged' },
  { key: '', label: 'All' },
];

export default function AlertsScreen() {
  const { signOut } = useAuth();
  const [filter, setFilter] = useState('open');
  const [items, setItems] = useState<Alert[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);

    try {
      setItems(await api.alerts(filter || undefined));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        await signOut();
      } else {
        setError(e instanceof Error ? e.message : 'Could not load alerts');
      }
    } finally {
      setLoading(false);
    }
  }, [filter, signOut]);

  useFocusEffect(useCallback(() => {
    void load();
  }, [load]));

  return (
    <View style={{ flex: 1, backgroundColor: colors.silt }}>
      <View style={s.tabs}>
        {FILTERS.map((item) => (
          <Pressable
            key={item.label}
            onPress={() => setFilter(item.key)}
            style={[s.tab, filter === item.key && s.tabOn]}
          >
            <Text style={[s.tabText, filter === item.key && { color: '#fff' }]}>
              {item.label}
            </Text>
          </Pressable>
        ))}
      </View>

      {error && <Text style={s.error}>{error}</Text>}

      <FlatList
        contentContainerStyle={{ padding: space.md, flexGrow: 1 }}
        data={items}
        keyExtractor={(item) => String(item.id)}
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
              ? 'Loading alerts...'
              : 'No alerts here. Readings are inside each pond’s normal range.')}
          </Text>
        }
        renderItem={({ item }) => (
          <AlertCard alert={item} onChanged={load} />
        )}
      />
    </View>
  );
}

const s = StyleSheet.create({
  tabs: {
    flexDirection: 'row',
    gap: space.sm,
    padding: space.md,
    paddingBottom: 0,
  },
  tab: {
    paddingVertical: 7,
    paddingHorizontal: 14,
    borderRadius: 20,
    backgroundColor: colors.card,
  },
  tabOn: { backgroundColor: colors.pond },
  tabText: { color: colors.ink, fontWeight: '600', fontSize: 14 },
  error: {
    color: colors.alarm,
    paddingHorizontal: space.md,
    paddingTop: space.sm,
  },
  empty: {
    color: colors.inkSoft,
    textAlign: 'center',
    marginTop: 60,
    fontSize: 15,
  },
});
