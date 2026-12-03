/// <reference types="vite/client" />

interface Window {
  __ASIDE_NATIVE_IOS__?: boolean;
  webkit?: {
    messageHandlers?: {
      asideNative?: { postMessage(message: 'openDeviceSettings' | 'theme:dark' | 'theme:light'): void };
    };
  };
}
