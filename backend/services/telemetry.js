import { Kafka } from 'kafkajs';
import crypto from 'crypto';

const KAFKA_BROKER = process.env.KAFKA_BROKER || 'localhost:9092';

const kafka = new Kafka({
  clientId: 'nexus-telemetry-emitter',
  brokers: [KAFKA_BROKER],
  retry: {
    retries: 5,
    initialRetryTime: 300
  }
});

const producer = kafka.producer();
let isConnected = false;

async function connectProducer() {
  if (isConnected) return;
  try {
    await producer.connect();
    isConnected = true;
  } catch (err) {
    isConnected = false;
  }
}

connectProducer();

export async function publishMetric(serviceName, metrics) {
  const event = {
    eventId: crypto.randomUUID(),
    timestamp: new Date().toISOString(),
    service: serviceName,
    metrics
  };

  if (!isConnected) {
    await connectProducer();
  }

  if (isConnected) {
    try {
      await producer.send({
        topic: 'metric-events',
        messages: [{ key: serviceName, value: JSON.stringify(event) }]
      });
    } catch {
      isConnected = false;
    }
  }

  return event;
}

export async function publishSystemEvent(serviceName, type, message, payload = {}) {
  const event = {
    eventId: crypto.randomUUID(),
    timestamp: new Date().toISOString(),
    service: serviceName,
    type,
    message,
    payload
  };

  if (!isConnected) {
    await connectProducer();
  }

  if (isConnected) {
    try {
      await producer.send({
        topic: 'system-events',
        messages: [{ key: serviceName, value: JSON.stringify(event) }]
      });
    } catch {
      isConnected = false;
    }
  }

  return event;
}
