import express from 'express';
import mongoose from 'mongoose';
import { Service, Incident, Event } from '../models.js';

const router = express.Router();

router.get('/health', async (req, res) => {
  const dbState = mongoose.connection.readyState;
  const isHealthy = dbState === 1;

  res.status(isHealthy ? 200 : 503).json({
    status: isHealthy ? 'UP' : 'DEGRADED',
    timestamp: new Date(),
    uptime: process.uptime(),
    database: {
      state: dbState,
      connected: isHealthy
    }
  });
});

router.post('/seed', async (req, res) => {
  const defaultServices = [
    {
      _id: 'order-service',
      name: 'Order Service',
      status: 'HEALTHY',
      dependencies: ['payment-service', 'inventory-service']
    },
    {
      _id: 'payment-service',
      name: 'Payment Service',
      status: 'HEALTHY',
      dependencies: ['redis', 'mongodb']
    },
    {
      _id: 'inventory-service',
      name: 'Inventory Service',
      status: 'HEALTHY',
      dependencies: ['mongodb']
    },
    {
      _id: 'redis',
      name: 'Redis Cache & Lock Cluster',
      status: 'HEALTHY',
      dependencies: []
    },
    {
      _id: 'mongodb',
      name: 'MongoDB Primary Database',
      status: 'HEALTHY',
      dependencies: []
    }
  ];

  for (const service of defaultServices) {
    await Service.findByIdAndUpdate(
      service._id,
      { ...service, lastHealthCheck: new Date() },
      { upsert: true, new: true }
    );
  }

  res.json({ success: true, message: 'Default services seeded successfully' });
});

router.get('/stats', async (req, res) => {
  const [totalServices, activeIncidents, resolvedIncidents, totalEvents] = await Promise.all([
    Service.countDocuments(),
    Incident.countDocuments({ status: { $ne: 'RESOLVED' } }),
    Incident.countDocuments({ status: 'RESOLVED' }),
    Event.countDocuments()
  ]);

  res.json({
    success: true,
    data: {
      totalServices,
      activeIncidents,
      resolvedIncidents,
      totalEvents
    }
  });
});

export default router;
