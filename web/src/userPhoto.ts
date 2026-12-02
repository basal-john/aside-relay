const PHOTO_KEY = 'asideUserPhoto';

/** Accepts only inline photos produced by the avatar picker. */
export function readUserPhoto() {
  try {
    const photo = localStorage.getItem(PHOTO_KEY);
    return photo?.startsWith('data:image/png;base64,') ? photo : undefined;
  } catch { return undefined; }
}

/** Writes the prepared photo only after decoding and resizing succeeded. */
export function saveUserPhoto(photo: string) {
  try {
    localStorage.setItem(PHOTO_KEY, photo);
    return true;
  } catch { return false; }
}

/** Crops a local image to a square and bounds its stored dimensions to 128 pixels. */
export async function resizeUserPhoto(file: File) {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const side = Math.min(image.naturalWidth, image.naturalHeight);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = Math.min(128, side);
    const context = canvas.getContext('2d');
    if (!context || !side) throw new Error('Photo could not be resized.');
    context.drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2, side, side, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/png');
  } finally { URL.revokeObjectURL(url); }
}
