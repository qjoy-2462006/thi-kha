// Next 16 removed `next lint`; eslint-config-next@16 ships native flat
// config arrays, so import them directly (no FlatCompat needed).
import coreWebVitals from "eslint-config-next/core-web-vitals";
import typescript from "eslint-config-next/typescript";

export default [
  ...coreWebVitals,
  ...typescript,
  {
    ignores: [
      ".next/**",
      "node_modules/**",
      "next-env.d.ts",
      "eslint.config.mjs",
    ],
  },
];
