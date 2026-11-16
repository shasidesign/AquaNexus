import React, { useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { useAuth } from '../auth';
import { colors, space } from '../theme';

export default function LoginScreen() {
  const { signIn } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await signIn(email.trim(), password);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not reach the server. Check the API address and try again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <View style={s.wrap}>
      <Text style={s.brand}>AquaSentinel</Text>
      <Text style={s.tag}>Know what is normal for each pond, and hear about it the moment it changes.</Text>
      <TextInput style={s.input} placeholder="Email" autoCapitalize="none" keyboardType="email-address"
        value={email} onChangeText={setEmail} placeholderTextColor={colors.inkSoft} />
      <TextInput style={s.input} placeholder="Password" secureTextEntry value={password}
        onChangeText={setPassword} placeholderTextColor={colors.inkSoft} />
      {error && <Text style={s.error}>{error}</Text>}
      <Pressable style={s.btn} onPress={submit} disabled={busy || !email || !password}>
        {busy ? <ActivityIndicator color="#fff" /> : <Text style={s.btnText}>Sign in</Text>}
      </Pressable>
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: colors.silt, justifyContent: 'center', padding: space.lg },
  brand: { color: colors.pond, fontSize: 34, fontWeight: '700' },
  tag: { color: colors.inkSoft, fontSize: 16, marginTop: space.sm, marginBottom: space.lg, lineHeight: 22 },
  input: { backgroundColor: colors.card, borderRadius: 10, padding: 14, fontSize: 16, color: colors.ink, marginBottom: space.sm },
  error: { color: colors.alarm, marginBottom: space.sm },
  btn: { backgroundColor: colors.pond, borderRadius: 10, padding: 15, alignItems: 'center', marginTop: space.sm },
  btnText: { color: '#fff', fontSize: 16, fontWeight: '600' },
});
