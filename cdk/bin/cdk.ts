#!/usr/bin/env node
import 'source-map-support/register';
import * as cdk from 'aws-cdk-lib';
import { OpsAgentGChatStack } from '../lib/ops-agent-gchat-stack';

const app = new cdk.App();

const secretName = app.node.tryGetContext('secretName') || 'ops-agent/google-chat-credentials';
const tableName = app.node.tryGetContext('tableName') || 'ops-agent-google-chat-mappings';
const agentSpaceId = app.node.tryGetContext('agentSpaceId') || 'default';
const ttlDays = Number(app.node.tryGetContext('ttlDays') || 90);
const alertEmail = app.node.tryGetContext('alertEmail') || '';

new OpsAgentGChatStack(app, 'OpsAgentGChatStack', {
  secretName,
  tableName,
  agentSpaceId,
  ttlDays,
  alertEmail,
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION || 'us-east-1',
  },
  description: 'AWS Ops Agent to Google Chat EventBridge Integration Stack',
});
