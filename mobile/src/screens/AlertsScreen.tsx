import React, { useCallback, useState } from 'react';
import { FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { Alert, api } from '../api';
import AlertCard from '../components/AlertCard';
import { colors, space } from '../theme';

const FILTERS = [
  { key: 'open', label: 'Open' },
  { key: 'acknowledged', label: 'Acknowledged' },
  { key: '', label: 'All' },
];

export default function AlertsScreen() {
  const [filter, setFilter] = useState('open');
  const [items, setItems] = useState<Alert[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try { setItems(await api.alerts(filter || undefined)); } finally { setLoading(false); }
  }, [filter]);

  useFocusEffect(useCallback(() => { load(); }, [load]));

  return (
    <View style={{ flex: 1, backgroundColor: colors.silt }}>
      <View style={s.tabs}>
        {FILTERS.map((f) => (
          <Pressable key={f.label} onPress={() => setFilter(f.key)} style={[s.tab, filter === f.key && s.tabOn]}>
            <Text style={[s.tabText, filter === f.key && { color: '#fff' }]}>{f.label}</Text>
          </Pressable>
        ))}
      </View>
      <FlatList
        contentContainerStyle={{ padding: space.md }}
        data={items}
        keyExtractor={(a) => String(a.id)}
        refreshControl={<RefreshControl refreshing={loading} onRefresh={load} tintColor={colors.pond} />}
        ListEmptyComponent={<Text style={s.empty}>No alerts here. Readings are inside each pond’s normal range.</Text>}
        renderItem={({ item }) => <AlertCard alert={item} onChanged={load} />}
      />
    </View>
  );
}

const s = StyleSheet.create({
  tabs: { flexDirection: 'row', gap: space.sm, padding: space.md, paddingBottom: 0 },
  tab: { paddingVertical: 7, paddingHorizontal: 14, borderRadius: 20, backgroundColor: colors.card },
  tabOn: { backgroundColor: colors.pond },
  tabText: { color: colors.ink, fontWeight: '600', fontSize: 14 },
  empty: { color: colors.inkSoft, textAlign: 'center', marginTop: 60, fontSize: 15 },
});
