import { defineConfig } from '@playwright/test';
export default defineConfig({testDir:'./tests',timeout:60000,use:{baseURL:process.env.DTP_TEST_URL||'http://127.0.0.1:8877',channel:'chrome',headless:true,viewport:{width:1440,height:1100}},reporter:[['list']],workers:1});
