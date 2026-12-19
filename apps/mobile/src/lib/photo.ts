// A photo to go with a question: taken with the camera (from the chat's + button), made small
// enough to send (longest side 1568 px, the size Claude reads best) and kept as base64 JPEG.
import { ImageManipulator, SaveFormat } from 'expo-image-manipulator';
import * as ImagePicker from 'expo-image-picker';
import { Alert } from 'react-native';

export type Photo = { uri: string; data: string; width: number; height: number };

const LONGEST = 1568;

async function shrink(asset: ImagePicker.ImagePickerAsset): Promise<Photo> {
  const ctx = ImageManipulator.manipulate(asset.uri);
  const { width: w, height: h } = asset;
  if (Math.max(w, h) > LONGEST) ctx.resize(w >= h ? { width: LONGEST } : { height: LONGEST });
  const img = await ctx.renderAsync();
  const out = await img.saveAsync({ format: SaveFormat.JPEG, compress: 0.7, base64: true });
  return { uri: out.uri, data: out.base64 ?? '', width: out.width, height: out.height };
}

const settingsMsg = 'Allow the camera for Mechanic Assistant in Settings to add a photo.';

/** Opens the camera; the photo, or null when cancelled. Without a camera (the simulator) offers the photo library. */
export async function takePhoto(): Promise<Photo | null> {
  const p = await ImagePicker.requestCameraPermissionsAsync();
  if (!p.granted) {
    Alert.alert('Camera', settingsMsg);
    return null;
  }
  try {
    const r = await ImagePicker.launchCameraAsync({ mediaTypes: ['images'], quality: 0.8 });
    return r.canceled || !r.assets?.[0] ? null : await shrink(r.assets[0]);
  } catch {
    // No camera on this device (e.g. the iOS simulator).
    return new Promise((resolve) => Alert.alert('No camera', 'This device has no camera. Choose a photo instead?', [
      { text: 'Cancel', style: 'cancel', onPress: () => resolve(null) },
      { text: 'Choose photo', onPress: () => choosePhoto().then(resolve, () => resolve(null)) },
    ]));
  }
}

async function choosePhoto(): Promise<Photo | null> {
  const r = await ImagePicker.launchImageLibraryAsync({ mediaTypes: ['images'], quality: 0.8 });
  return r.canceled || !r.assets?.[0] ? null : shrink(r.assets[0]);
}
