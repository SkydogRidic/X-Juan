/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE?: string;
  readonly VITE_DIGITAL_HUMAN?: string;
  readonly VITE_XMOV_APP_ID?: string;
  readonly VITE_XMOV_APP_SECRET?: string;
  readonly VITE_XMOV_GATEWAY?: string;
  readonly VITE_XMOV_AUTH_HEADER?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
