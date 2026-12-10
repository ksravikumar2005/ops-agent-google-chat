/**
 * AWS Ops Agent <-> Google Chat Bidirectional App (Google Apps Script)
 *
 * Allows engineers to trigger AWS Ops Agent investigations directly from any
 * Google Chat Space using slash commands (/investigate) or @mentions, with
 * ZERO public AWS Lambda URLs or API Gateways.
 *
 * Configuration (set in Apps Script > Project Settings > Script Properties):
 *   OPS_AGENT_WEBHOOK_URL       = https://event-ai.<region>.api.aws/webhook/generic/<id>
 *   OPS_AGENT_WEBHOOK_AUTH_TYPE = api_key   (or "hmac" for HMAC-SHA256 signing)
 *   OPS_AGENT_WEBHOOK_SECRET    = <Your AWS Ops Agent Webhook API Key or HMAC Secret>
 *   DEFAULT_SERVICE_NAME        = google-chat (optional)
 */

var COMMAND_INVESTIGATE = 1;
var COMMAND_HELP = 2;

/**
 * Triggered when a user @mentions the app in a space or sends a direct message.
 */
function onMessage(event) {
  var message = event.message || {};
  var rawText = (message.argumentText || message.text || "").trim();

  // Handle slash command routed via onMessage on legacy Chat App configs
  if (message.slashCommand && message.slashCommand.commandId) {
    return handleCommandById(String(message.slashCommand.commandId), rawText, event);
  }

  // Strip leading @mention if argumentText was empty
  var cleaned = rawText.replace(/^@\S+\s*/, "").trim();
  if (!cleaned || /^help$/i.test(cleaned)) {
    return buildHelpCard();
  }

  // Strip optional leading "investigate" keyword
  var symptom = cleaned.replace(/^\/?investigate\s*/i, "").trim();
  if (!symptom) {
    return buildHelpCard();
  }

  return triggerOpsAgentInvestigation(symptom, event);
}

/**
 * Triggered when a user invokes a configured App Command (e.g. /investigate or /ops-help).
 */
function onAppCommand(event) {
  var meta = event.appCommandMetadata || {};
  var cmdId = String(meta.appCommandId || "");
  var message = event.message || {};
  var argText = (message.argumentText || "").trim();
  return handleCommandById(cmdId, argText, event);
}

/**
 * Triggered when the app is added to a Google Chat Space.
 */
function onAddedToSpace(event) {
  var spaceName = (event.space && event.space.displayName) ? event.space.displayName : "this space";
  return {
    cardsV2: [
      {
        cardId: "ops-agent-welcome",
        card: {
          header: {
            title: "AWS Ops Agent Connected",
            subtitle: "Ready for incident investigations in " + spaceName
          },
          sections: [
            {
              widgets: [
                {
                  textParagraph: {
                    text: "Use <b>/investigate &lt;symptom&gt;</b> or mention <b>@AWS Ops Agent &lt;symptom&gt;</b> to start an autonomous AWS investigation. Progress and Root Cause Analysis (RCA) will reply directly in the same thread."
                  }
                }
              ]
            }
          ]
        }
      }
    ]
  };
}

function handleCommandById(commandId, argText, event) {
  if (commandId === String(COMMAND_HELP)) {
    return buildHelpCard();
  }
  if (!argText) {
    return {
      text: "Please describe the AWS issue to investigate. Example: /investigate High 504 errors on checkout ALB"
    };
  }
  return triggerOpsAgentInvestigation(argText, event);
}

/**
 * Parse optional priority tag at start of message, e.g. [CRITICAL], [P1], [HIGH], [LOW].
 */
function parsePriorityAndText(inputText) {
  var priority = "HIGH";
  var text = inputText;
  var match = inputText.match(/^\[(CRITICAL|P1|SEV1|HIGH|P2|SEV2|MEDIUM|P3|LOW|P4|MINIMAL)\]\s*/i);
  if (match) {
    var token = match[1].toUpperCase();
    if (token === "CRITICAL" || token === "P1" || token === "SEV1") {
      priority = "CRITICAL";
    } else if (token === "HIGH" || token === "P2" || token === "SEV2") {
      priority = "HIGH";
    } else if (token === "MEDIUM" || token === "P3") {
      priority = "MEDIUM";
    } else if (token === "LOW" || token === "P4") {
      priority = "LOW";
    } else if (token === "MINIMAL") {
      priority = "MINIMAL";
    }
    text = inputText.slice(match[0].length).trim();
  }
  return { priority: priority, text: text || inputText };
}

/**
 * Send the exact AWS Ops Agent incident schema directly to the Built-In Webhook.
 * Supports both API Key (Bearer token) and HMAC-SHA256 signing.
 */
function triggerOpsAgentInvestigation(rawSymptom, event) {
  var props = PropertiesService.getScriptProperties();
  var webhookUrl = (props.getProperty("OPS_AGENT_WEBHOOK_URL") || "").trim();
  var authType = (props.getProperty("OPS_AGENT_WEBHOOK_AUTH_TYPE") || "api_key").trim().toLowerCase();
  var secret = (props.getProperty("OPS_AGENT_WEBHOOK_SECRET") || "").trim();
  var defaultService = (props.getProperty("DEFAULT_SERVICE_NAME") || "google-chat").trim();

  if (!webhookUrl || !secret) {
    return {
      text: "Configuration missing: set OPS_AGENT_WEBHOOK_URL and OPS_AGENT_WEBHOOK_SECRET in Apps Script Project Settings > Script Properties."
    };
  }

  var spaceObj = event.space || {};
  var messageObj = event.message || {};
  var threadObj = messageObj.thread || {};
  var userObj = event.user || {};

  var spaceName = spaceObj.name || "spaces/UNKNOWN";
  var spaceDisplay = spaceObj.displayName || spaceName;
  var threadName = threadObj.name || "";
  var requester = userObj.displayName || userObj.email || "Google Chat User";

  // Extract short spaceId/threadId for correlation tag [GChat SPACE/THREAD]
  var spaceId = spaceName.indexOf("/") >= 0 ? spaceName.split("/").pop() : spaceName;
  var threadId = threadName.indexOf("/") >= 0 ? threadName.split("/").pop() : ("msg-" + Date.now());
  var correlationTag = threadName ? ("[GChat " + spaceId + "/" + threadId + "] ") : "";

  var parsed = parsePriorityAndText(rawSymptom);
  var timestamp = new Date().toISOString();

  var payload = {
    eventType: "incident",
    incidentId: threadName || ("gchat-" + spaceId + "-" + threadId),
    action: "created",
    priority: parsed.priority,
    title: (correlationTag + parsed.text).slice(0, 240),
    description: "Requested from Google Chat (" + spaceDisplay + ") by " + requester + ":\n" + parsed.text,
    timestamp: timestamp,
    service: spaceDisplay || defaultService,
    data: {
      googleChatThreadName: threadName,
      googleChatSpaceName: spaceName,
      googleChatSpaceDisplayName: spaceDisplay,
      requester: requester
    }
  };

  var bodyString = JSON.stringify(payload);
  var headers = {
    "Accept": "application/json"
  };

  if (authType === "hmac") {
    var signatureBytes = Utilities.computeHmacSha256Signature(
      timestamp + ":" + bodyString,
      secret,
      Utilities.Charset.UTF_8
    );
    var signature = Utilities.base64Encode(signatureBytes);
    headers["x-amzn-event-timestamp"] = timestamp;
    headers["x-amzn-event-signature"] = signature;
  } else {
    headers["Authorization"] = "Bearer " + secret;
  }

  var fetchOptions = {
    method: "post",
    contentType: "application/json",
    headers: headers,
    payload: bodyString,
    muteHttpExceptions: true
  };

  try {
    var response = UrlFetchApp.fetch(webhookUrl, fetchOptions);
    var statusCode = response.getResponseCode();
    var responseText = response.getContentText() || "";

    if (statusCode >= 200 && statusCode < 300) {
      return {
        cardsV2: [
          {
            cardId: "ops-agent-dispatched-" + Date.now(),
            card: {
              header: {
                title: "Sent to AWS Ops Agent",
                subtitle: "Priority: " + parsed.priority + " | Auth: " + (authType === "hmac" ? "HMAC-SHA256" : "API Key")
              },
              sections: [
                {
                  widgets: [
                    {
                      decoratedText: {
                        topLabel: "Investigation Request",
                        text: parsed.text,
                        wrapText: true
                      }
                    },
                    {
                      decoratedText: {
                        topLabel: "Requested By",
                        text: requester
                      }
                    },
                    {
                      textParagraph: {
                        text: "AWS Ops Agent has received this incident. Live updates and the final Root Cause Analysis (RCA) will post automatically right here in this thread."
                      }
                    }
                  ]
                }
              ]
            }
          }
        ]
      };
    }

    console.error("AWS Ops Agent webhook error HTTP " + statusCode + ": " + responseText);
    return {
      text: "AWS Ops Agent webhook returned HTTP " + statusCode + ". Verify OPS_AGENT_WEBHOOK_URL, OPS_AGENT_WEBHOOK_AUTH_TYPE, and OPS_AGENT_WEBHOOK_SECRET in Script Properties."
    };
  } catch (err) {
    console.error("Failed to call AWS Ops Agent webhook: " + err);
    return {
      text: "Error reaching AWS Ops Agent webhook: " + err.toString()
    };
  }
}

function buildHelpCard() {
  return {
    cardsV2: [
      {
        cardId: "ops-agent-help",
        card: {
          header: {
            title: "AWS Ops Agent for Google Chat",
            subtitle: "Bi-directional autonomous incident investigation"
          },
          sections: [
            {
              header: "How to Trigger an Investigation",
              widgets: [
                {
                  textParagraph: {
                    text: "<b>1. Slash Command:</b> /investigate Why is checkout ALB returning 504 errors?<br><b>2. Mention:</b> @AWS Ops Agent [P1] RDS CPU spiked to 99% in us-east-1<br><b>3. Optional Priority Prefix:</b> [CRITICAL], [HIGH], [MEDIUM], [LOW]"
                  }
                }
              ]
            }
          ]
        }
      }
    ]
  };
}
