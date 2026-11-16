import React from 'react';
import { ActivityIndicator, Pressable, Text, View } from 'react-native';
import { NavigationContainer } from '@react-navigation/native';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { StatusBar } from 'expo-status-bar';
import { AuthProvider, useAuth } from './src/auth';
import AlertsScreen from './src/screens/AlertsScreen';
import LoginScreen from './src/screens/LoginScreen';
import PondDetailScreen from './src/screens/PondDetailScreen';
import PondListScreen from './src/screens/PondListScreen';
import { colors } from './src/theme';

export type RootStackParamList = {
  Ponds: undefined;
  PondDetail: { pondId: number; name: string };
  Alerts: undefined;
};

const Stack = createNativeStackNavigator<RootStackParamList>();

function Root() {
  const { ready, signedIn, signOut } = useAuth();
  if (!ready) {
    return <View style={{ flex: 1, justifyContent: 'center' }}><ActivityIndicator color={colors.pond} /></View>;
  }
  if (!signedIn) return <LoginScreen />;
  return (
    <Stack.Navigator screenOptions={{ headerTintColor: colors.pond, headerStyle: { backgroundColor: colors.silt }, headerShadowVisible: false }}>
      <Stack.Screen name="Ponds" component={PondListScreen}
        options={({ navigation }) => ({
          title: 'My ponds',
          headerLeft: () => <Pressable onPress={signOut}><Text style={{ color: colors.inkSoft }}>Sign out</Text></Pressable>,
          headerRight: () => <Pressable onPress={() => navigation.navigate('Alerts')}><Text style={{ color: colors.pond, fontWeight: '600' }}>Alerts</Text></Pressable>,
        })} />
      <Stack.Screen name="PondDetail" component={PondDetailScreen} options={({ route }) => ({ title: route.params.name })} />
      <Stack.Screen name="Alerts" component={AlertsScreen} />
    </Stack.Navigator>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <NavigationContainer>
        <StatusBar style="dark" />
        <Root />
      </NavigationContainer>
    </AuthProvider>
  );
}
