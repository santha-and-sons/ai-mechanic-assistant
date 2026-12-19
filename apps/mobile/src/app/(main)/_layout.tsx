// The main screens, one at a time: Ask (the landing page and the chat), Vehicles, Upload and
// Settings. No tab bar: the ☰ menu at the top left of each screen moves between them.
import { Stack } from 'expo-router';

import { c } from '@/lib/theme';

export default function MainLayout() {
  return <Stack screenOptions={{ headerShown: false, animation: 'fade', contentStyle: { backgroundColor: c.canvas } }} />;
}
