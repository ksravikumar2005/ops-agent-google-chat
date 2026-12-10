import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as destinations from 'aws-cdk-lib/aws-lambda-destinations';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch';
import * as cwActions from 'aws-cdk-lib/aws-cloudwatch-actions';
import * as sns from 'aws-cdk-lib/aws-sns';
import * as snsSubs from 'aws-cdk-lib/aws-sns-subscriptions';

export interface OpsAgentGChatStackProps extends cdk.StackProps {
  readonly secretName?: string;
  readonly tableName?: string;
  readonly agentSpaceId?: string;
  readonly ttlDays?: number;
  readonly alertEmail?: string;
}

export class OpsAgentGChatStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: OpsAgentGChatStackProps) {
    super(scope, id, props);

    const secretName = props?.secretName || 'ops-agent/google-chat-credentials';
    const tableName = props?.tableName || 'ops-agent-google-chat-mappings';
    const ttlDays = props?.ttlDays ?? 90;
    const alertEmail = (props?.alertEmail || '').trim();

    // 1. DynamoDB Table for taskId <-> Google Chat thread.name Mapping
    const mappingTable = new dynamodb.Table(this, 'OpsAgentGChatTable', {
      tableName,
      partitionKey: { name: 'taskId', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      pointInTimeRecovery: true,
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
      timeToLiveAttribute: 'expiresAt',
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });

    // 2. SQS Dead-Letter Queue (14-day retention, SSE-SQS, TLS enforced)
    const eventHandlerDlq = new sqs.Queue(this, 'EventHandlerDLQ', {
      queueName: `${this.stackName}-EventHandler-DLQ`,
      retentionPeriod: cdk.Duration.days(14),
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      enforceSSL: true,
    });

    // 3. Reference Existing Secrets Manager Secret
    const gchatSecret = secretsmanager.Secret.fromSecretNameV2(
      this,
      'GoogleChatCredentialsSecret',
      secretName
    );

    // 4. Outbound & Thread Correlation EventHandler Lambda (Python 3.12, arm64, X-Ray Active, no public URL)
    const eventHandlerLambda = new lambda.Function(this, 'EventHandlerLambda', {
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.ARM_64,
      handler: 'event_handler.lambda_handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '../../src/lambda')),
      timeout: cdk.Duration.seconds(60),
      memorySize: 256,
      tracing: lambda.Tracing.ACTIVE,
      logRetention: logs.RetentionDays.ONE_MONTH,
      retryAttempts: 2,
      maxEventAge: cdk.Duration.hours(1),
      onFailure: new destinations.SqsDestination(eventHandlerDlq),
      environment: {
        GCHAT_SECRET_NAME: secretName,
        DYNAMODB_TABLE_NAME: mappingTable.tableName,
        LOG_LEVEL: 'INFO',
        TTL_DAYS: String(ttlDays),
      },
      description: 'Synchronizes AWS Ops Agent lifecycle events to Google Chat Cards v2 threads',
    });

    // Grant Least-Privilege Permissions
    mappingTable.grantReadWriteData(eventHandlerLambda);
    gchatSecret.grantRead(eventHandlerLambda);
    eventHandlerDlq.grantSendMessages(eventHandlerLambda);
    eventHandlerLambda.addToRolePolicy(
      new iam.PolicyStatement({
        actions: [
          'aidevops:GetBacklogTask',
          'aidevops:ListRecommendations',
          'aidevops:ListJournalRecords',
          'aidevops:GetAgentSpace',
          'aidevops:ListAgentSpaces',
          'devops-agent:GetBacklogTask',
          'devops-agent:ListRecommendations',
          'devops-agent:ListJournalRecords',
          'devops-agent:GetAgentSpace',
          'devops-agent:ListAgentSpaces',
          'ops-agent:GetBacklogTask',
          'ops-agent:ListRecommendations',
          'ops-agent:ListJournalRecords',
          'ops-agent:GetAgentSpace',
          'ops-agent:ListAgentSpaces',
        ],
        resources: ['*'],
      })
    );

    // 5. Amazon EventBridge Rule for 'aws.aidevops' source
    const eventRule = new events.Rule(this, 'OpsAgentInvestigationRule', {
      description: 'Filters AWS Ops Agent investigation events for Google Chat routing',
      eventPattern: {
        source: ['aws.aidevops', 'custom.aidevops', 'ops.agent.test'],
        detailType: [{ prefix: 'Investigation' } as any],
      },
    });

    eventRule.addTarget(
      new targets.LambdaFunction(eventHandlerLambda, {
        deadLetterQueue: eventHandlerDlq,
        maxEventAge: cdk.Duration.hours(1),
        retryAttempts: 5,
      })
    );

    // 6. CloudWatch Alarms + Optional SNS Email Alerts
    let alertTopic: sns.Topic | undefined;
    if (alertEmail) {
      alertTopic = new sns.Topic(this, 'AlertTopic', {
        topicName: `${this.stackName}-Alerts`,
        displayName: 'AWS Ops Agent Google Chat Alerts',
        enforceSSL: true,
      });
      alertTopic.addSubscription(new snsSubs.EmailSubscription(alertEmail));
    }

    const errorAlarm = new cloudwatch.Alarm(this, 'LambdaErrorAlarm', {
      alarmName: `${this.stackName}-EventHandler-Errors`,
      alarmDescription: 'Alerts when EventHandler Lambda fails to process an AWS Ops Agent event.',
      metric: eventHandlerLambda.metricErrors({ period: cdk.Duration.minutes(5), statistic: 'Sum' }),
      threshold: 1,
      evaluationPeriods: 1,
      comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    const throttleAlarm = new cloudwatch.Alarm(this, 'LambdaThrottleAlarm', {
      alarmName: `${this.stackName}-EventHandler-Throttles`,
      alarmDescription: 'Alerts when EventHandler Lambda invocations are throttled.',
      metric: eventHandlerLambda.metricThrottles({ period: cdk.Duration.minutes(5), statistic: 'Sum' }),
      threshold: 1,
      evaluationPeriods: 1,
      comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    const dlqAlarm = new cloudwatch.Alarm(this, 'DLQMessagesAlarm', {
      alarmName: `${this.stackName}-EventHandler-DLQ-Messages`,
      alarmDescription: 'Alerts when failed AWS Ops Agent events land in the Dead-Letter Queue.',
      metric: eventHandlerDlq.metricApproximateNumberOfMessagesVisible({
        period: cdk.Duration.minutes(5),
        statistic: 'Maximum',
      }),
      threshold: 1,
      evaluationPeriods: 1,
      comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    if (alertTopic) {
      const snsAction = new cwActions.SnsAction(alertTopic);
      errorAlarm.addAlarmAction(snsAction);
      errorAlarm.addOkAction(snsAction);
      throttleAlarm.addAlarmAction(snsAction);
      throttleAlarm.addOkAction(snsAction);
      dlqAlarm.addAlarmAction(snsAction);
      dlqAlarm.addOkAction(snsAction);
    }

    // Outputs
    new cdk.CfnOutput(this, 'TableNameOutput', {
      value: mappingTable.tableName,
      description: 'DynamoDB State Table Name (retained on delete)',
      exportName: 'OpsAgentGChat-TableName',
    });

    new cdk.CfnOutput(this, 'LambdaArnOutput', {
      value: eventHandlerLambda.functionArn,
      description: 'Event Handler Lambda ARN (arm64 Graviton2, X-Ray Active)',
      exportName: 'OpsAgentGChat-LambdaArn',
    });

    new cdk.CfnOutput(this, 'EventRuleArnOutput', {
      value: eventRule.ruleArn,
      description: 'EventBridge Rule ARN',
      exportName: 'OpsAgentGChat-RuleArn',
    });

    new cdk.CfnOutput(this, 'DeadLetterQueueUrlOutput', {
      value: eventHandlerDlq.queueUrl,
      description: 'SQS Dead-Letter Queue URL',
      exportName: 'OpsAgentGChat-DLQUrl',
    });

    if (alertTopic) {
      new cdk.CfnOutput(this, 'AlertTopicArnOutput', {
        value: alertTopic.topicArn,
        description: 'SNS Alert Topic ARN',
        exportName: 'OpsAgentGChat-AlertTopicArn',
      });
    }
  }
}
