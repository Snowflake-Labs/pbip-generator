// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  serverExternalPackages: ["snowflake-sdk"],
  poweredByHeader: false,
};
export default nextConfig;
