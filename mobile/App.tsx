import React from 'react';
import {
  ActivityIndicator,
  Alert as RNAlert,
  Pressable,
  Text,
  View,
} from 'react-native';
import { NavigationContainer } from '@react-navigation/native';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { StatusBar } from 'expo-status-bar';
import { AuthProvider, useAuth } from './src/auth';
import AlertsScreen from './src/screens/AlertsScreen';
import LoginScreen from './src/screens/LoginScreen';
import PondDetailScreen from './src/screens/PondDetailScreen';
import PondListScreen from './src/screens/PondListScreen';
import { colors, space } from './src/theme';

export type RootStackParamList = {
  Ponds: undefined;
  PondDetail: { pondId: number; name: string };
  Alerts: undefined;
};

const Stack = createNativeStackNavigator<RootStackParamList>();

function Root() {
  const {
    ready,
    signedIn,
    signOut,
    organizations,
    activeOrganization,
    switchOrganization,
  } = useAuth();

  if (!ready) {
    return (
      <View style={{ flex: 1, justifyContent: 'center' }}>
        <ActivityIndicator color={colors.pond} />
      </View>
    );
  }

  if (!signedIn) return <LoginScreen />;

  const chooseOrganization = () => {
    if (organizations.length < 2) {
      RNAlert.alert(
        'Organization',
        activeOrganization?.name ?? 'No active organization',
      );
      return;
    }

    RNAlert.alert(
      'Switch organization',
      'Choose which organization you want to work in.',
      [
        ...organizations.map((org) => ({
          text: `${org.name}${org.id === activeOrganization?.id ? ' (Current)' : ''}`,
          onPress: () => {
            if (org.id !== activeOrganization?.id) {
              switchOrganization(org.id).catch((error) => {
                RNAlert.alert(
                  'Could not switch organization',
                  error instanceof Error ? error.message : 'Please try again.',
                );
              });
            }
          },
        })),
        { text: 'Cancel', style: 'cancel' as const },
      ],
    );
  };

  return (
    <Stack.Navigator
      key={activeOrganization?.id ?? 'no-organization'}
      screenOptions={{
        headerTintColor: colors.pond,
        headerStyle: { backgroundColor: colors.silt },
        headerShadowVisible: false,
      }}
    >
      <Stack.Screen
        name="Ponds"
        component={PondListScreen}
        options={({ navigation }) => ({
          title: activeOrganization?.name ?? 'My ponds',
          headerLeft: () => (
            <Pressable onPress={() => signOut()}>
              <Text style={{ color: colors.inkSoft }}>Sign out</Text>
            </Pressable>
          ),
          headerRight: () => (
            <View style={{ flexDirection: 'row', alignItems: 'center', gap: space.md }}>
              {organizations.length > 1 && (
                <Pressable onPress={chooseOrganization}>
                  <Text style={{ color: colors.pond, fontWeight: '600' }}>Switch</Text>
                </Pressable>
              )}
              <Pressable onPress={() => navigation.navigate('Alerts')}>
                <Text style={{ color: colors.pond, fontWeight: '600' }}>Alerts</Text>
              </Pressable>
            </View>
          ),
        })}
      />
      <Stack.Screen
        name="PondDetail"
        component={PondDetailScreen}
        options={({ route }) => ({ title: route.params.name })}
      />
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
